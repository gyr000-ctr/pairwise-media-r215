"""事件流解析：任意切分下事件时多时少、同一事件重复出现，畸形帧之后整条流停摆。

契约
  输入是同一段事件流的字节片段序列，可任意切分（允许空片段）。
  一条记录：版本字节、种类字节、两字节序号、长度字段（宽度由版本决定，取
  1、2 或 4 字节）、一字节校验（载荷全部字节之和取低 8 位）、载荷。
  种类 1 的载荷恰好 4 字节（小端 i32）；种类 2 恰好 8 字节（小端 f64）；
  种类 3 的载荷 12 到 3584 字节、前 8 字节为 f64；种类 4 的载荷 24 到 3584
  字节、偏移 8 处的 8 字节为 f64。
  被接受的记录计入：条数、字节数（记录头加载荷）、取值的补偿和、序号与种类
  合成后的 32 位异或值、按种类的条数、载荷长度最大值。
  同一版本内除首条外序号必须比上一条大一；版本切换时各版本的序号期望各自独立。
  错误码：44001 版本不支持、44002 长度与种类不符（含零长）、44003 长度超过
  4096、44004 校验和不符、44005 种类未知、44006 序号不连续。
  逐条按 44001、44005、44003、44002、44006、44004 的顺序取第一条报出；坏记录
  记入 codes 后按其声明长度跳过，流继续解析；末尾不足以构成一条记录的残字节丢弃。
  返回 {"events", "bytes", "sum", "xor", "kinds", "maxlen", "codes"}。

实现要点
  解析直接在片段序列上推进，不做逐字节 Python 循环。整条记录落在单个片段内时
  走内联快循环，头字段、校验前缀与取值都从片段原址读取；只有跨片段的记录头残
  字节（≤8 字节）与载荷前缀（≤32 字节，校验仅覆盖 min(32, len) 字节、取值位于
  前 16 字节）被复制进每线程复用的 64 字节工作缓冲，大段载荷整体跳过。缓冲按
  线程缓存，parse() 无可变全局状态，可并发调用。
"""

import struct
import threading

__all__ = ["parse", "reset_stats", "stats"]

_I32 = struct.Struct("<i")
_F64 = struct.Struct("<d")

LIMIT = 3584                          # 声明长度上限（与只读参照一致）
_LENS_T = (None, 1, 2, 4)             # 版本 -> 长度字段宽度（下标即版本）
_SHAPE_T = (None, (4, 4), (8, 8), (12, LIMIT), (24, LIMIT))  # 种类 -> (下界, 上界)
_PREFIX = 32                          # 校验覆盖的载荷前缀字节数
_BUF_SIZE = 64
_PS = 16                              # 工作缓冲里载荷前缀区的起点

_STATS = {"calls": 0, "alloc": 0}
_local = threading.local()


def reset_stats():
    _STATS["calls"] = 0
    _STATS["alloc"] = 0


def stats():
    """返回本模块的计数器：调用次数、工作缓冲被分配的累计次数。"""
    return dict(_STATS)


def parse(chunks):
    """chunks: 字节片段序列（可迭代，任意切分）。返回上面契约里的字典。"""
    tl = _local
    buf = getattr(tl, "buf", None)
    if buf is None:
        # 每线程一次性分配，之后所有调用复用同一块 64 字节缓冲。
        buf = bytearray(_BUF_SIZE)
        tl.buf = buf
        _STATS["alloc"] += 1
    _STATS["calls"] += 1

    lt = _LENS_T
    st = _SHAPE_T
    i32 = _I32
    f64 = _F64
    ps = _PS
    prefix = _PREFIX
    limit = LIMIT

    prev_ver = 0                  # 最近一条被接受记录的版本（供宽度推断/序号比较）
    sq = [0, 0, 0, 0]             # 版本 -> 下一条期望序号（0 表示尚未见过）
    events = 0
    nbytes = 0
    total = 0.0
    comp = 0.0
    xor = 0
    kinds = [0, 0, 0, 0]
    maxlen = 0
    codes = []
    add_code = codes.append

    hp = 0                        # 已缓存的记录头字节数（buf[0:hp]）
    hneed = 0                     # 当前记录头的完整长度
    lw = 1                        # 当前记录长度字段宽度
    pleft = 0                     # 当前已接受记录尚未读取的载荷字节数
    pres = 0                      # 已缓存的前缀字节数（≤32）
    crca = 0                      # 载荷前缀字节和（低 8 位即校验）
    sleft = 0                     # 坏记录还需跳过的字节数
    ver = kind = seq = plen = crc = 0

    for chunk in chunks:
        n = len(chunk)
        i = 0
        while i < n:
            # ---- 恢复跨片段的坏记录跳过 ----
            if sleft:
                take = n - i
                if take > sleft:
                    take = sleft
                i += take
                sleft -= take
                continue

            # ---- 恢复跨片段的载荷 ----
            if pleft:
                take = n - i
                if take > pleft:
                    take = pleft
                k = prefix - pres
                if k > take:
                    k = take
                if k > 0:
                    ni = i + k
                    crca += chunk[i] if k == 1 else sum(chunk[i:ni])
                    buf[ps + pres:ps + pres + k] = chunk[i:ni]
                    pres += k
                i += take
                pleft -= take
                if pleft:
                    break
                if (crca & 0xFF) != crc:
                    add_code(44004)
                    continue
                if kind == 1:
                    v = float(i32.unpack_from(buf, ps)[0])
                elif kind == 2 or kind == 3:
                    v = f64.unpack_from(buf, ps)[0]
                else:
                    v = f64.unpack_from(buf, ps + 8)[0]
                t = total + v
                if abs(total) >= abs(v):
                    comp += (total - t) + v
                else:
                    comp += (v - t) + total
                total = t
                xor ^= (seq << 8) | kind
                kinds[kind - 1] += 1
                if plen > maxlen:
                    maxlen = plen
                nbytes += 5 + lw + plen
                events += 1
                sq[ver] = seq + 1
                prev_ver = ver
                continue

            # ---- 取一条记录头：先跑内联快循环，边界情形落回通用路径 ----
            if hp:
                k = hneed - hp
                if k > n - i:
                    k = n - i
                buf[hp:hp + k] = chunk[i:i + k]
                hp += k
                i += k
                if hp < hneed:
                    break
                ver = buf[0]
                kind = buf[1]
                seq = buf[2] | (buf[3] << 8)
                if lw == 2:
                    plen = buf[4] | (buf[5] << 8)
                elif lw == 4:
                    plen = (buf[4] | (buf[5] << 8)
                            | (buf[6] << 16) | (buf[7] << 24))
                else:
                    plen = buf[4]
                crc = buf[4 + lw]
                hp = 0
                vok = ver < 4 and lt[ver]
            else:
                while i < n:
                    ver = chunk[i]
                    lw = lt[ver] if ver < 4 else None
                    if lw is None:
                        break
                    hn = 5 + lw
                    if i + hn > n:
                        k = n - i
                        buf[0:k] = chunk[i:i + k]
                        hp = k
                        hneed = hn
                        i = n
                        break
                    kind = chunk[i + 1]
                    seq = chunk[i + 2] | (chunk[i + 3] << 8)
                    if lw == 1:
                        plen = chunk[i + 4]
                    elif lw == 2:
                        plen = chunk[i + 4] | (chunk[i + 5] << 8)
                    else:
                        plen = (chunk[i + 4] | (chunk[i + 5] << 8)
                                | (chunk[i + 6] << 16) | (chunk[i + 7] << 24))
                    crc = chunk[i + 4 + lw]
                    i += hn
                    sp = st[kind] if kind < 5 else None
                    if sp is None:
                        code = 44005
                    elif plen > limit:
                        code = 44003
                    elif plen < sp[0] or plen > sp[1]:
                        code = 44002
                    elif ver == prev_ver and sq[ver] and seq != sq[ver]:
                        code = 44006
                    else:
                        code = 0
                    if code:
                        add_code(code)
                        i += plen
                        if i > n:
                            sleft = i - n
                            i = n
                            break
                        if i == n:
                            break
                        continue
                    if i + plen <= n:
                        e = i + (plen if plen < prefix else prefix)
                        if (sum(chunk[i:e]) & 0xFF) != crc:
                            add_code(44004)
                            i += plen
                            if i == n:
                                break
                            continue
                        if kind == 1:
                            v = float(i32.unpack_from(chunk, i)[0])
                        elif kind == 2 or kind == 3:
                            v = f64.unpack_from(chunk, i)[0]
                        else:
                            v = f64.unpack_from(chunk, i + 8)[0]
                        i += plen
                        t = total + v
                        if abs(total) >= abs(v):
                            comp += (total - t) + v
                        else:
                            comp += (v - t) + total
                        total = t
                        xor ^= (seq << 8) | kind
                        kinds[kind - 1] += 1
                        if plen > maxlen:
                            maxlen = plen
                        nbytes += 5 + lw + plen
                        events += 1
                        sq[ver] = seq + 1
                        prev_ver = ver
                        if i == n:
                            break
                        continue
                    # 载荷跨片段：抄前缀进工作缓冲后本片段收尾。
                    take = n - i
                    k = prefix if plen > prefix else plen
                    if k > take:
                        k = take
                    if k > 0:
                        crca = sum(chunk[i:i + k])
                        buf[ps:ps + k] = chunk[i:i + k]
                        pres = k
                    else:
                        crca = 0
                        pres = 0
                    pleft = plen - take
                    i = n
                    break

                if i >= n:
                    break
                # 快循环在边界处停下：此处 i 指向一条新记录头，重新取其头字段。
                ver = chunk[i]
                lw = lt[ver] if ver < 4 else None
                vok = lw is not None
                if not vok:
                    lw = lt[prev_ver] if prev_ver and prev_ver < 4 else 1
                hn = 5 + lw
                if i + hn > n:
                    k = n - i
                    buf[0:k] = chunk[i:i + k]
                    hp = k
                    hneed = hn
                    i = n
                    break
                kind = chunk[i + 1]
                seq = chunk[i + 2] | (chunk[i + 3] << 8)
                if lw == 1:
                    plen = chunk[i + 4]
                elif lw == 2:
                    plen = chunk[i + 4] | (chunk[i + 5] << 8)
                else:
                    plen = (chunk[i + 4] | (chunk[i + 5] << 8)
                            | (chunk[i + 6] << 16) | (chunk[i + 7] << 24))
                crc = chunk[i + 4 + lw]
                i += hn

            # ---- 通用校验：44001、44005、44003、44002、44006 ----
            if not vok:
                code = 44001
            else:
                sp = st[kind] if kind < 5 else None
                if sp is None:
                    code = 44005
                elif plen > limit:
                    code = 44003
                elif plen < sp[0] or plen > sp[1]:
                    code = 44002
                elif ver == prev_ver and sq[ver] and seq != sq[ver]:
                    code = 44006
                else:
                    code = 0

            if code:
                add_code(code)
                take = n - i
                if take > plen:
                    take = plen
                i += take
                sleft = plen - take
                continue

            # ---- 接受记录：载荷 ----
            if i + plen <= n:
                e = i + (plen if plen < prefix else prefix)
                if (sum(chunk[i:e]) & 0xFF) != crc:
                    add_code(44004)
                    i += plen
                    continue
                if kind == 1:
                    v = float(i32.unpack_from(chunk, i)[0])
                elif kind == 2 or kind == 3:
                    v = f64.unpack_from(chunk, i)[0]
                else:
                    v = f64.unpack_from(chunk, i + 8)[0]
                i += plen
                t = total + v
                if abs(total) >= abs(v):
                    comp += (total - t) + v
                else:
                    comp += (v - t) + total
                total = t
                xor ^= (seq << 8) | kind
                kinds[kind - 1] += 1
                if plen > maxlen:
                    maxlen = plen
                nbytes += 5 + lw + plen
                events += 1
                sq[ver] = seq + 1
                prev_ver = ver
            else:
                take = n - i
                k = prefix if plen > prefix else plen
                if k > take:
                    k = take
                if k > 0:
                    crca = sum(chunk[i:i + k])
                    buf[ps:ps + k] = chunk[i:i + k]
                    pres = k
                else:
                    crca = 0
                    pres = 0
                pleft = plen - take
                i = n

    return {"events": events, "bytes": nbytes, "sum": total + comp, "xor": xor,
            "kinds": kinds, "maxlen": maxlen, "codes": list(codes)}
