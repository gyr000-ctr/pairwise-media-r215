"""分批结果合并组件（q25_batchjoin）。

线格式（字节流，可任意切分，允许空片段）：
  头 16 字节：批数 u32 LE | 每批条数上限 u32 LE | 全局基准 f64 LE（位于偏移 8）。
  批：ver(u8) | cnt（ver=1 时 1 字节、ver=2 时 2 字节、ver=3 时 4 字节，小端）|
      w(f64 LE) | seq(u16 LE) | cnt 个 f64 LE 取值。

合并口径（与 check.expect_from 的高精度口径一致）：
  权重和 = Σ_批 (w × 该批条数 cnt)；
  加权总量 = Σ_批 (w × 该批全部取值之和 × 全局基准 base)；
  比值 = 加权总量 / 权重和。
  所有聚合只依赖逻辑字节流的内容与顺序，与上游切块方式、批次到达次序无关。

序号规则（与只读参照逐字一致）：
  seq_next 按版本字节各自记账；仅当“本批版本 == 上一条已完成批的版本”且该版本
  已出现过时，要求 seq == seq_next[ver]，否则记 46006 并跳过该批。版本切换后
  各版本的期望序号独立延续（即各自复位到本版本的序号空间）。

错误码（每批至多一个，按下列优先级）：
  46001 版本不支持（ver ∉ {1,2,3}；条数字段宽度回退为上一已接受版本的宽度，
        若无则 1 字节）——记入 codes，按声明 cnt×8 字节跳过取值区，流继续；
  46002 条数为 0 或超过 512——同上跳过；
  46003 权重非正或非有限——同上跳过；
  46004 取值非有限（NaN/±Inf）——记入 codes，丢弃该批并跳过其声明取值区，流继续；
  46006 序号不连续——记入 codes，按声明条数跳过，流继续；
  46005 头部不足 16 字节，或全局基准非有限/非正——直接抛出 ValueError(46005)。
  末尾不足一个完整批的残字节（含被截断的末批）整体丢弃，不产生错误码。

实现要点（资源/吞吐）：
  * 解析器是有界流式游标：热路径（单个片段内含完整批）直接在原字节上按偏移
    用 struct 取头、用 memoryview.cast("d") 零拷贝得到双精度视图，绝不切批、
    不复制取值；跨片段的字段才并入线程内复用的 64 字节 scratch。
  * 每批取值用 math.fsum（C 实现的 Shewchuk 精确部分和）归约，全局总量/权重
    用 Neumaier 补偿累加，数值精度远高于 1e-12 相对容差。
  * 工作缓冲（scratch）每线程惰性分配一次并跨调用复用；_STATS["alloc"] 只统计
    新工作缓冲的分配次数，_STATS["calls"] 统计 parse 调用次数。
  * 无任何全局可变解析状态，8 线程并发各自持有游标与 scratch，结果与单线程一致。

公开 API：parse(chunks) -> {"batches": int, "values": int, "weight": float,
"total": float, "ratio": float, "codes": list[int]}；reset_stats()/stats() 供
检查脚本读取计数器。
"""

import math
import struct
import threading

CAP = 512
HDR = 16
_LENS = {1: 1, 2: 2, 3: 4}
_F64 = struct.Struct("<d")
_U16 = struct.Struct("<H")

# 模块级计数器：calls=parse 调用次数；alloc=工作缓冲被分配的累计次数。
_STATS = {"calls": 0, "alloc": 0}
_TLS = threading.local()


def reset_stats():
    """清零计数器（检查脚本在每个规模档前调用）。"""
    _STATS["calls"] = 0
    _STATS["alloc"] = 0


def stats():
    """返回计数器快照：{"calls": n, "alloc": n}。"""
    return dict(_STATS)


class _Scratch:
    """每线程复用的小型装配缓冲。跨片段读取字段时把至多 14 字节拼进 buf。"""

    __slots__ = ("buf",)

    def __init__(self):
        self.buf = bytearray(64)


def _scratch():
    sc = getattr(_TLS, "scratch", None)
    if sc is None:
        sc = _Scratch()
        _TLS.scratch = sc
        _STATS["alloc"] += 1
    return sc


class _Cursor:
    """跨任意字节片段的顺序游标。

    take(n) 返回 (buffer, offset)，描述从当前位置开始的恰好 n 个连续字节：
      - 当前片段剩余足够时，返回原片段本身与偏移（零拷贝，调用方立即解包）；
      - 跨片段时，把 n 字节拼进复用 scratch 并返回 (scratch.buf, 0)；
      - 流结束且不足 n 字节时返回 None。
    skip(n) 按字节丢弃 n 个逻辑字节（跨片段不复制）。
    """

    __slots__ = ("it", "chunk", "pos", "mv", "scratch")

    def __init__(self, chunks, scratch):
        self.it = iter(chunks)
        self.chunk = b""
        self.pos = 0
        self.mv = None
        self.scratch = scratch

    def _next_chunk(self):
        for c in self.it:
            if len(c):
                self.chunk = c
                self.pos = 0
                self.mv = memoryview(c) if not isinstance(c, memoryview) else c
                return True
        self.chunk = b""
        self.pos = 0
        self.mv = None
        return False

    def take(self, n):
        if n <= 0:
            return self.chunk, self.pos
        rem = len(self.chunk) - self.pos
        if rem >= n:
            off = self.pos
            self.pos += n
            return self.chunk, off
        sb = self.scratch.buf
        dst = 0
        while dst < n:
            if rem <= 0:
                if not self._next_chunk():
                    return None
                rem = len(self.chunk)
            k = n - dst
            if rem < k:
                k = rem
            sb[dst:dst + k] = self.chunk[self.pos:self.pos + k]
            dst += k
            self.pos += k
            rem -= k
        return sb, 0

    def skip(self, n):
        while n > 0:
            rem = len(self.chunk) - self.pos
            if rem >= n:
                self.pos += n
                return
            n -= rem
            self.pos = len(self.chunk)
            if not self._next_chunk():
                return


def _neumier_add(s, c, x):
    """Neumaier 补偿求和一步，返回 (新和, 新补偿)。与只读参照同一形式。"""
    t = s + x
    if abs(s) >= abs(x):
        c += (s - t) + x
    else:
        c += (x - t) + s
    return t, c


def _finite_values(view):
    """快速归约一个连续双精度视图；返回 (批取值和, 是否全部有限)。

    正常语料全部有限：math.fsum 给出正确舍入的批和，且结果必有限，
    因此绝大多数批次只付一次 C 级 fsum 的代价、不做逐值 Python 扫描。
    仅当批和非有限（含非有限取值或极端溢出）时才逐值甄别 46004。
    """
    bs = math.fsum(view)
    if math.isfinite(bs):
        return bs, True
    for x in view:
        if not math.isfinite(x):
            return bs, False
    return bs, True


def parse(chunks):
    """合并分批结果字节流。

    参数 chunks：字节片段的可迭代对象（任意切分，允许空片段）；也接受单个
    bytes/bytearray/memoryview。返回契约字典；遇到 46005 致命情形抛出
    ValueError，其 args[0] 为错误编号 46005。
    """
    _STATS["calls"] += 1
    if isinstance(chunks, (bytes, bytearray, memoryview)):
        chunks = [chunks]

    cur = _Cursor(chunks, _scratch())
    codes = []
    seq_next = {}
    prev_ver = 0

    nb = 0
    nvals = 0
    total = 0.0
    tcomp = 0.0
    weight = 0.0
    wcomp = 0.0

    # ---- 16 字节全局头：不足即 46005；基准必须是有限正数 ----
    hdr = cur.take(HDR)
    if hdr is None:
        raise ValueError(46005)
    hb, ho = hdr
    base = _F64.unpack_from(hb, ho + 8)[0]
    if not (base > 0.0) or base != base or base == math.inf:
        raise ValueError(46005)

    # ---- 批循环 ----
    while True:
        vr = cur.take(1)
        if vr is None:
            break  # 流正常结束（含末尾残字节已被游标耗尽的情形）
        vb, vo = vr
        ver = vb[vo]

        # 条数字段宽度由版本决定；未知版本回退到上一已接受版本的宽度（同参照）。
        lw = _LENS.get(ver)
        if lw is None:
            lw = _LENS.get(prev_ver, 1)

        gh = cur.take(lw + 10)  # cnt(lw) + w(8) + seq(2)
        if gh is None:
            break  # 批头部被截断：残批丢弃，结束
        gb, go = gh
        cnt = int.from_bytes(gb[go:go + lw], "little")
        w = _F64.unpack_from(gb, go + lw)[0]
        seq = _U16.unpack_from(gb, go + lw + 8)[0]

        # 校验优先级与只读参照一致：每批至多一个错误码。
        code = 0
        if ver not in _LENS:
            code = 46001
        elif not (0 < cnt <= CAP):
            code = 46002
        elif not (w > 0.0) or w != w or w == math.inf:
            code = 46003
        elif ver == prev_ver and ver in seq_next and seq != seq_next[ver]:
            code = 46006

        if code:
            codes.append(code)
            cur.skip(cnt * 8 if cnt > 0 else 0)  # 按声明条数跳过取值区
            continue

        vbytes = cnt * 8
        p = cur.pos
        if len(cur.chunk) - p >= vbytes:
            # 热路径：取值区完整落在当前片段内，零拷贝双精度视图 + C 级归约。
            dv = cur.mv[p:p + vbytes].cast("d")
            cur.pos = p + vbytes
            bs, all_finite = _finite_values(dv)
            if not all_finite:
                codes.append(46004)
                continue  # 整批丢弃；游标已越过其声明取值区，流继续
        else:
            # 跨片段/超细切分路径：逐 8 字节读取，Neumaier 归约并查有限性。
            bs = 0.0
            bc = 0.0
            bad = False
            truncated = False
            for i in range(cnt):
                fr = cur.take(8)
                if fr is None:
                    truncated = True
                    break
                fb, fo2 = fr
                x = _F64.unpack_from(fb, fo2)[0]
                if not math.isfinite(x):
                    bad = True
                    remaining = (cnt - i - 1) * 8
                    if remaining:
                        cur.skip(remaining)
                    break
                bs, bc = _neumier_add(bs, bc, x)
            if truncated:
                break  # 末批取值区截断：残批整体丢弃
            if bad:
                codes.append(46004)
                continue
            bs = bs + bc

        # ---- 接受该批：按契约口径聚合（顺序只取决于逻辑流，与切分/次序无关）----
        g = w * bs * base
        total, tcomp = _neumier_add(total, tcomp, g)
        wb = w * cnt
        weight, wcomp = _neumier_add(weight, wcomp, wb)
        nvals += cnt
        nb += 1
        seq_next[ver] = seq + 1
        prev_ver = ver

    wt = weight + wcomp
    tt = total + tcomp
    ratio = tt / wt if wt > 0.0 else 0.0
    return {
        "batches": nb,
        "values": nvals,
        "weight": wt,
        "total": tt,
        "ratio": ratio,
        "codes": codes,
    }
