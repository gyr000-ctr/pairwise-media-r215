"""分帧回放：同一段回放换切块粒度后，末态参数与整段喂入对不上，帧边界处出现漂移。

契约
  输入是同一段回放的字节片段序列，可任意切分（允许空片段）。
  头 16 字节：参数个数、帧数、全局基准。每帧：版本字节、条数、该帧基准、
  序号（字段宽度由版本决定）、若干数值。
  每帧先取该帧数值的正确舍入和 fs（math.fsum，等价于高精度求和后一次舍入），
  令 g = fs * 帧基准 * 全局基准；以已接受帧序号对参数个数取模定位分量，把该分量
  上一帧留下的动量衰减一半后并入 g，再把动量的四分之一累加到该分量上；同时把
  g 累加进总量。分量累加与总量累加均带与只读参照同构的补偿项，末态返回
  acc + 补偿。
  版本切换时各分量动量清零（已累加的量与总量保留），该版本首帧不做序号检查，
  其后每帧序号必须比上一帧大一（按该版本字段宽度回绕）。
  被跳过的帧不更新任何状态，也不计入帧数与数值数。
  错误码：43001 版本不支持、43002 帧条数为 0、43003 基准非正或非有限、
  43004 参数个数越界、43005 头部不足 16 字节、43006 序号不连续。
  43001、43002、43003（帧级）、43006 为跳过型：记入 codes 后跳过该帧继续解析；
  43004、43003（全局基准）、43005 直接抛出 ValueError。末尾不足一帧的残字节丢弃。
  返回 {"params", "mom", "values", "frames", "total", "codes"}。

实现说明（性能 / 资源）
  * 解析器按线格式声明长度直接跳帧，绝不在字节粒度上跑 Python 状态机；
    载荷双精度通过 memoryview.cast("d") 零拷贝交给 math.fsum（C 层精确补偿
    求和），每数值成本与切块方式无关。
  * 跨 chunk 的拼装只使用每线程一块可复用 scratch（最大 255*8=2040 字节），
    整块输入时全程走 memoryview 快路径、不复制载荷；解析器状态全部在调用栈上，
    线程间无共享可变状态，八线程并发结果与单线程一致。
"""

import math
import struct
import threading

_STATS = {"calls": 0, "alloc": 0}
_TLS = threading.local()

_HEAD = struct.Struct("<IId")    # K(u32) | 保留帧数(u32) | base(f64)，共 16 字节
_PREFIX = struct.Struct("<BBd")  # ver(u8) | cnt(u8) | scale(f64)，共 10 字节
_F64 = struct.Struct("<d")
_SCRATCH_CAP = 255 * 8           # cnt 为 u8，单帧载荷上限 2040 字节


def reset_stats():
    _STATS["calls"] = 0
    _STATS["alloc"] = 0


def stats():
    """返回本模块的计数器：调用次数、工作缓冲被分配的累计次数。"""
    return dict(_STATS)


def _scratch(n=0):
    """每线程一块跨调用复用的拼装缓冲，按需求自适应扩容；仅跨 chunk 拼装时取用。"""
    buf = getattr(_TLS, "scratch", None)
    if buf is None:
        buf = bytearray(max(n, 64))
        _TLS.scratch = buf
        _STATS["alloc"] += 1
    elif n > len(buf):
        buf = bytearray(max(n, len(buf) * 2))
        _TLS.scratch = buf
        _STATS["alloc"] += 1
    return buf


class _Reader:
    """跨任意切块的定长读取器。

    take(n) 优先返回当前 chunk 内的零拷贝 memoryview 切片；只有 n 横跨 chunk
    边界时才把字节拼装进复用 scratch。返回的 view 只在下一次 take/skip 之前有效
    （所有使用方都在当次调用内同步消费完）。
    """

    __slots__ = ("it", "cur", "idx", "scratch")

    def __init__(self, chunks):
        self.it = iter(chunks)
        self.cur = None        # 当前 chunk 的 memoryview
        self.idx = 0
        self.scratch = None   # 仅在跨 chunk 拼装时懒取的每线程复用缓冲

    def _pull(self):
        for ch in self.it:
            if len(ch) == 0:
                continue
            self.cur = memoryview(ch)
            self.idx = 0
            return True
        self.cur = None
        self.idx = 0
        return False

    def _copy_from_cur(self, sc, dst, need):
        """从当前 chunk 的光标处最多拷贝 need 字节到 sc[dst:]，返回实际拷贝数。"""
        cur = self.cur
        avail = len(cur) - self.idx
        t = need if need <= avail else avail
        if t > 0:
            sc[dst:dst + t] = cur[self.idx:self.idx + t]
            self.idx += t
        return t

    def take(self, n):
        """读取恰好 n 字节；流中剩余不足 n 时返回 None。"""
        if self.cur is None:
            if not self._pull():
                return None
        elif self.idx >= len(self.cur):
            # 当前 chunk 已耗尽：先推进，流尾直接判定，避免为探测 EOF 分配缓冲
            if not self._pull():
                return None
        cur = self.cur
        if self.idx + n <= len(cur):
            view = cur[self.idx:self.idx + n]
            self.idx += n
            return view
        # n 横跨 chunk 边界：把各段拼装进每线程复用缓冲
        sc = self.scratch
        if sc is None or n > len(sc):
            sc = _scratch(n)
            self.scratch = sc
        got = self._copy_from_cur(sc, 0, n)
        while got < n:
            if not self._pull():
                return None
            got += self._copy_from_cur(sc, got, n - got)
        return memoryview(sc)[:n]

    def skip(self, n):
        """丢弃 n 字节（坏帧载荷）；遇到流尾则提前结束。"""
        while n > 0:
            cur = self.cur
            if cur is None:
                if not self._pull():
                    return
                cur = self.cur
            rem = len(cur) - self.idx
            if rem >= n:
                self.idx += n
                return
            self.idx = len(cur)
            n -= rem
            if not self._pull():
                return


def _seq_width(ver, prev_ver):
    if ver == 1:
        return 1
    if ver == 2:
        return 2
    if ver == 3:
        return 4
    # 不支持的版本：序号宽度按上一个已接受版本的宽度来吃帧头（与只读参照一致）
    return 1 if prev_ver in (0, 1) else (2 if prev_ver == 2 else 4)


def replay(chunks):
    """chunks: 字节片段序列（可迭代，任意切分）。返回契约里的字典。"""
    _STATS["calls"] += 1
    rd = _Reader(chunks)

    head = rd.take(16)
    if head is None:
        raise ValueError(43005)
    K = _HEAD.unpack_from(head, 0)[0]
    base = _F64.unpack_from(head, 8)[0]
    if not (1 <= K <= 16):
        raise ValueError(43004)
    if not (base > 0.0) or base != base or base == math.inf:
        raise ValueError(43003)

    mom = [0.0] * K
    acc = [0.0] * K
    acomp = [0.0] * K
    total = 0.0
    tcomp = 0.0
    nvals = 0
    nfr = 0
    prev_ver = 0
    seq_next = {}
    codes = []

    while True:
        pfx = rd.take(10)
        if pfx is None:
            break  # 末尾不足 10 字节的残头丢弃
        ver, cnt, scale = _PREFIX.unpack_from(pfx, 0)

        w = _seq_width(ver, prev_ver)
        seqb = rd.take(w)
        if seqb is None:
            break  # 序号字段残缺：整帧残片丢弃
        seq = int.from_bytes(seqb, "little")

        # 校验顺序与只读参照完全一致
        if ver not in (1, 2, 3):
            codes.append(43001)
            rd.skip(cnt * 8)
            continue
        if cnt == 0:
            codes.append(43002)
            continue
        if not (scale > 0.0) or scale != scale or scale == math.inf:
            codes.append(43003)
            rd.skip(cnt * 8)
            continue
        if ver == prev_ver and ver in seq_next and seq != seq_next[ver]:
            codes.append(43006)
            rd.skip(cnt * 8)
            continue

        pay = rd.take(cnt * 8)
        if pay is None:
            break  # 载荷残缺：末尾残帧丢弃，不计错误码
        fs = math.fsum(pay.cast("d"))
        g = fs * scale * base

        if ver != prev_ver:
            for j in range(K):
                mom[j] = 0.0
            prev_ver = ver

        j = nfr % K
        m = mom[j] * 0.5 + g
        mom[j] = m
        step = m * 0.25
        nt = acc[j] + step
        if abs(acc[j]) >= abs(step):
            acomp[j] += (acc[j] - nt) + step
        else:
            acomp[j] += (step - nt) + acc[j]
        acc[j] = nt

        tt = total + g
        if abs(total) >= abs(g):
            tcomp += (total - tt) + g
        else:
            tcomp += (g - tt) + total
        total = tt

        nfr += 1
        nvals += cnt
        seq_next[ver] = seq + 1

    return {
        "params": [acc[i] + acomp[i] for i in range(K)],
        "mom": list(mom),
        "values": nvals,
        "frames": nfr,
        "total": total + tcomp,
        "codes": codes,
    }
