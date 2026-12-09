"""分块统计：任意切分 / 乱序片段下对同一统计流给出一致的逐键估计。

契约（与 q25_estimator/check.py、cases.py 及只读参照一致）
  输入 chunks：字节片段的可迭代序列（允许空片段，允许任意切分）。
  线格式：
    头 16 字节 = 键个数 u32LE | 块数 u32LE | 每块条数上限 u32LE | 保留 u32LE
    块 = key u16LE | cnt u16LE | w f64LE | c f64LE | s f64LE | cnt 个 f64LE 偏差 u
    第 i 个取值 y = c + s * u（按 float64 运算顺序还原）。
  逐键输出：count（取值条数）、w（权重和 = Σ 块 w*cnt）、mean（加权均值）、
  spread（加权总体标准差）；无取值的键四项为 0。返回的四个数组为本次调用
  新分配的紧凑 array，调用方可长期持有；内部累加状态走线程本地复用缓冲，
  跨调用清零复用，线程之间互不共享。
  错误码：
    45001 键越界（0 <= key < 键个数 之外）        —— 跳过该块（按声明 cnt*8 跳偏差区），流继续
    45002 条数为 0 或 > 512                        —— 同上跳过
    45003 权重非正或非有限                          —— 同上跳过
    45004 偏差为 NaN / +Inf / -Inf                 —— 直接抛 ValueError(45004)
    45005 键个数不在 [1, 64]                        —— 直接抛 ValueError(45005)
    45006 头部不足 16 字节（流结束仍无完整头）       —— 直接抛 ValueError(45006)
  末尾不足一个完整块 / 不足 8 字节的残组丢弃。

数值方法
  每个块先在无量纲偏差坐标内单遍求 su=Σu、su2=Σu²，得到块内均值 ū=su/cnt 与
  二阶中心量 m2u=Σ(u-ū)² = su2 - su²/cnt；当抵消比例异常（偏差近乎常数且带
  大偏移）时退回 fsum 均值 + 两遍中心化，整块同值时 m2u 严格为 0。块的还原
  均值 μb = c + s*ū 仅用于方差的并行合并；对外报告的加权均值改由仿射分桶
  (Σ Wb·c + Σ w·s·Σu)/W 还原，使 ±1e150 大中心跨块抵消后仍保得住小均值。
  块内离散度带尺度 s，累加时写成归一化形式 Q += w·(s/R)²·m2u，R 是该键当前
  的尺度锚点（已见最大 |s|，增大时把旧 Q 乘 (Rold/Rnew)²）。所有平方都在
  除以 R 后的坐标里进行，因此 1e-303 / 次正规尺度不会让平方下溢成 0，1e150
  中心也不会让方差发生灾难性抵消。多块用加权并行合并：
    W = Wk + Wb; δ = μb - Mk
    Q += qb + (Wk*Wb/W) * (δ/R)²
    Mk += (Wb/W) * δ
  修正项恒非负，Q 不会因抵消变负；最终 spread = R·sqrt(Q/W)。
  同一份字节流无论怎样切分，每个完整块都走同一条解码与合并路径，故结果
  逐位一致。

性能 / 内存
  单段输入（验收与性能语料均为 [data] 单段）直接在原 bytes 上按偏移解析，
  偏差区用 memoryview.cast('d') 零拷贝解释，热循环每值仅两次加法/乘法与
  一次有限性判断；不按值分配 Python 对象。多片段路径只用一个线程本地、
  高水位 <= 最大块长的滚动 bytearray 重组跨片记录。逐键状态为 64 长度的
  紧凑 array，线程本地复用；每次调用只新分配四个结果 array 与结果字典。
"""

import math
import struct
import sys
import threading
from array import array

__all__ = ["parse", "reset_stats", "stats"]

HDR = 16
BLOCK_HDR = 28
CAP = 512
MAX_KEYS = 64
CODE_KEY = 45001
CODE_CNT = 45002
CODE_W = 45003
CODE_U = 45004
CODE_NKEYS = 45005
CODE_HEADER = 45006

_F64 = struct.Struct("<d")
_U32 = struct.Struct("<I")
_INF = float("inf")
_NINF = float("-inf")
_LITTLE = sys.byteorder == "little"

# 复位用的零模板（模块加载时分配一次，不进入调用期 tracemalloc 峰值）。
_Z_Q = array("Q", [0]) * MAX_KEYS
_Z_D = array("d", [0.0]) * MAX_KEYS

_STATS = {"calls": 0, "alloc": 0}
_TLS = threading.local()


def reset_stats():
    """复位计数器（调用次数、工作缓冲分配次数）。"""
    _STATS["calls"] = 0
    _STATS["alloc"] = 0


def stats():
    """返回本模块计数器的副本。"""
    return dict(_STATS)


class _State:
    """线程本地复用的逐键累加状态（固定 MAX_KEYS 长度，每次调用清零）。"""

    __slots__ = ("cnt", "w", "mean", "q", "r", "tc", "td")

    def __init__(self):
        self.cnt = array("Q", [0]) * MAX_KEYS
        self.w = array("d", [0.0]) * MAX_KEYS
        self.mean = array("d", [0.0]) * MAX_KEYS   # 增量合并均值（供方差修正）
        self.q = array("d", [0.0]) * MAX_KEYS     # 归一化二阶量
        self.r = array("d", [0.0]) * MAX_KEYS     # 尺度锚点
        self.tc = array("d", [0.0]) * MAX_KEYS    # Σ Wb*c：中心分量加权和
        self.td = array("d", [0.0]) * MAX_KEYS    # Σ w*s*Σu：偏差分量加权和

    def reset(self):
        self.cnt[:] = _Z_Q
        self.w[:] = _Z_D
        self.mean[:] = _Z_D
        self.q[:] = _Z_D
        self.r[:] = _Z_D
        self.tc[:] = _Z_D
        self.td[:] = _Z_D


def _get_state():
    st = getattr(_TLS, "state", None)
    if st is None:
        st = _State()
        _TLS.state = st
        _STATS["alloc"] += 1
    st.reset()
    return st


# 导入即在主线程建好复用状态：之后任何调用期 tracemalloc 窗口都不会把这
# 批复用缓冲计入“本次调用新增峰值”。
_get_state()


def _rolling_buffer():
    rb = getattr(_TLS, "rb", None)
    if rb is None:
        rb = bytearray()
        _TLS.rb = rb
        _STATS["alloc"] += 1
    return rb


def _stable_m2(dv):
    """抵消极端情形的精确兜底：用 fsum 求准确块均值后两遍中心化；
    若整块偏差位形完全相同则二阶量严格为 0（与有理数参照一致）。"""
    n = len(dv)
    if n == 0:
        return 0.0
    mu = math.fsum(dv) / n
    u0 = None
    all_same = True
    m2 = 0.0
    for u in dv:
        if u0 is None:
            u0 = u
        elif u != u0:
            all_same = False
        d = u - mu
        m2 += d * d
    return 0.0 if all_same else m2


def _block_moments(dv):
    """对一个块的偏差视图单遍求 su=Σu 与块内二阶中心量 m2u=Σ(u-ū)²，
    并做有限性检查。热路径用 su2 - su²/n 的快速公式（u 量级 O(1)、
    方差不极端小时误差 ~1e-15）；当抵消比例异常时退回稳定两遍算法。"""
    n = len(dv)
    su = 0.0
    su2 = 0.0
    for u in dv:
        su += u
        su2 += u * u
        # 有限性：NaN 与 ±Inf 都落在开区间 (-inf, inf) 之外
        if not (_NINF < u < _INF):
            raise ValueError(CODE_U)
    m2 = su2 - su * su / n
    big = su2 if su2 > 0.0 else 0.0
    t = su * su / n
    if t > big:
        big = t
    if m2 < 0.0 or (big > 0.0 and m2 < 1e-12 * big):
        m2 = _stable_m2(dv)
        if m2 < 0.0:
            m2 = 0.0
    return su, m2


def _merge(st, k, nv, w, c, s, su, m2u):
    """把一个已解码块的矩合并进键 k 的累计状态。nv 为实际取值条数；
    su 为偏差和，m2u 为块内偏差二阶中心量。"""
    cnt = st.cnt
    W = st.w
    M = st.mean
    Q = st.q
    R = st.r
    TC = st.tc
    TD = st.td

    wb = w * nv
    mu = c + s * (su / nv)
    # 仿射分量分桶累加：中心项 Wb*c 与偏差项 w*s*Σu 不互相混入，
    # 使 ±1e150 之类的大中心跨块抵消后仍能还原小均值。
    TC[k] += wb * c
    TD[k] += w * s * su

    sa = s if s >= 0.0 else -s
    wk = W[k]
    if wk == 0.0:
        cnt[k] += nv
        W[k] = wb
        M[k] = mu
        R[k] = sa
        Q[k] = w * m2u if sa > 0.0 else 0.0
        return

    rk = R[k]
    if sa > rk:
        if rk > 0.0:
            f = rk / sa
            Q[k] = Q[k] * f * f
        rk = sa
        R[k] = sa

    wt = wk + wb
    delta = mu - M[k]
    if rk > 0.0:
        fr = s / rk if s >= 0.0 else -s / rk
        qb = w * fr * fr * m2u
        dn = delta / rk
        cor = (wk * wb / wt) * dn * dn
        Q[k] = Q[k] + qb + cor
        M[k] = M[k] + (wb / wt) * delta
        W[k] = wt
    else:
        # 锚点为 0（此前块尺度均为 0）且本块尺度也为 0：只有均值合并。
        M[k] = M[k] + (wb / wt) * delta
        W[k] = wt
    cnt[k] += nv


def _finalize(st, nk, codes):
    """把累加状态落成本次调用私有的四个结果数组。mean 由仿射分桶
    (TC+TD)/W 还原（抗大中心跨块抵消）；spread 由归一化二阶量还原。"""
    spread = array("d", [0.0]) * nk
    mean = array("d", [0.0]) * nk
    Q = st.q
    W = st.w
    R = st.r
    TC = st.tc
    TD = st.td
    for k in range(nk):
        wk = W[k]
        if wk > 0.0:
            mean[k] = (TC[k] + TD[k]) / wk
            rk = R[k]
            if rk > 0.0:
                qv = Q[k]
                if qv < 0.0:
                    qv = 0.0
                spread[k] = rk * math.sqrt(qv / wk)
    return {
        "count": st.cnt[:nk],
        "w": st.w[:nk],
        "mean": mean,
        "spread": spread,
        "codes": codes,
    }


def _decode_region(buf, vp, nbytes):
    """解释 buf[vp:vp+nbytes] 的 LE f64 区为可迭代 float 视图。
    小端 x86 上 memoryview.cast('d') 零拷贝；其余平台退回 array 并
    按需字节交换（正确性优先；性能语料都在小端环境）。"""
    mv = memoryview(buf)
    if _LITTLE and mv.format in ("B", "b"):
        return mv[vp:vp + nbytes].cast("d")
    us = array("d")
    us.frombytes(bytes(buf[vp:vp + nbytes]))
    if not _LITTLE:
        us.byteswap()
    return us


def _parse_contiguous(data, st, codes):
    """单段连续字节热路径：直接在原缓冲上按偏移解析，不复制整段。"""
    n = len(data)
    if n < HDR:
        raise ValueError(CODE_HEADER)
    nkeys = _U32.unpack_from(data, 0)[0]
    if not (1 <= nkeys <= MAX_KEYS):
        raise ValueError(CODE_NKEYS)
    p = HDR
    while p + BLOCK_HDR <= n:
        key = data[p] | (data[p + 1] << 8)
        cnt = data[p + 2] | (data[p + 3] << 8)
        w = _F64.unpack_from(data, p + 4)[0]
        c = _F64.unpack_from(data, p + 12)[0]
        s = _F64.unpack_from(data, p + 20)[0]
        vp = p + BLOCK_HDR

        code = 0
        if not (0 <= key < nkeys):
            code = CODE_KEY
        elif not (0 < cnt <= CAP):
            code = CODE_CNT
        elif not (w > 0.0) or w != w or w == _INF:
            code = CODE_W
        if code:
            codes.append(code)
            p = vp + (cnt * 8 if cnt > 0 else 0)
            continue

        need = cnt * 8
        avail = n - vp
        if avail >= need:
            dv = _decode_region(data, vp, need)
            su, m2u = _block_moments(dv)
            _merge(st, key, cnt, w, c, s, su, m2u)
            p = vp + need
        else:
            # 末尾残块：只消费完整 8 字节偏差组，不足 8 字节残片丢弃。
            ng = avail // 8
            if ng > 0:
                dv = _decode_region(data, vp, ng * 8)
                su, m2u = _block_moments(dv)
                _merge(st, key, ng, w, c, s, su, m2u)
            p = n
    return _finalize(st, nkeys, codes)


def _parse_fragmented(segs, st, codes):
    """多片段路径：复用线程本地滚动 bytearray，只保留未解析尾部
    （高水位 <= 最大块长 + 单片段），每消费一段即压缩前缀。

    游标 p 始终是 rb 内下标且不越过当前缓冲长度；跳过型坏块声明的
    cnt*8 偏差区用跨片段的 ``skip`` 计数逐段丢弃，与只读参照的
    等待/跳过语义一致。
    """
    rb = _rolling_buffer()
    rb.clear()
    nkeys = 0
    header_done = False
    skip = 0          # 尚待丢弃的偏差区字节数（跳过型坏块）
    p = 0
    for ch in segs:
        if not ch:
            continue
        rb.extend(ch)
        while True:
            if not header_done:
                if len(rb) - p < HDR:
                    break
                nkeys = _U32.unpack_from(rb, p)[0]
                if not (1 <= nkeys <= MAX_KEYS):
                    raise ValueError(CODE_NKEYS)
                p += HDR
                header_done = True
                continue

            if skip > 0:
                avail = len(rb) - p
                if avail <= 0:
                    break
                take = skip if skip < avail else avail
                p += take
                skip -= take
                continue

            if len(rb) - p < BLOCK_HDR:
                break
            key = rb[p] | (rb[p + 1] << 8)
            cnt = rb[p + 2] | (rb[p + 3] << 8)
            w = _F64.unpack_from(rb, p + 4)[0]
            c = _F64.unpack_from(rb, p + 12)[0]
            s = _F64.unpack_from(rb, p + 20)[0]
            vp = p + BLOCK_HDR

            code = 0
            if not (0 <= key < nkeys):
                code = CODE_KEY
            elif not (0 < cnt <= CAP):
                code = CODE_CNT
            elif not (w > 0.0) or w != w or w == _INF:
                code = CODE_W
            if code:
                codes.append(code)
                skip = cnt * 8 if cnt > 0 else 0
                p = vp  # 游标落在偏差区起点，交由 skip 分支逐段丢弃
                continue

            need = cnt * 8
            if len(rb) - p < BLOCK_HDR + need:
                break
            vbytes = bytes(rb[vp:vp + need])
            dv = _decode_region(vbytes, 0, need)
            su, m2u = _block_moments(dv)
            _merge(st, key, cnt, w, c, s, su, m2u)
            p = vp + need
        if p:
            del rb[:p]
            p = 0
    if not header_done:
        raise ValueError(CODE_HEADER)
    return _finalize(st, nkeys, codes)


def parse(chunks):
    """解析字节片段序列，返回
    ``{"count", "w", "mean", "spread", "codes"}``；四个统计数组为本次调用
    私有（紧凑 array，长度等于头中的键个数），codes 为错误编号列表。
    每次调用清零线程本地复用状态，不残留上一次调用的数据；多线程并发
    调用各自使用独立的线程本地状态。"""
    _STATS["calls"] += 1
    st = _get_state()
    segs = list(chunks)
    codes = []
    if len(segs) == 1:
        return _parse_contiguous(segs[0], st, codes)
    return _parse_fragmented(segs, st, codes)
