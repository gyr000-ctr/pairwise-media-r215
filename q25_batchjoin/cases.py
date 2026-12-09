"""分批结果合并语料（按种子生成）。

线格式（字节流，可任意切分）：
  头 16 字节：批数 u32 LE | 每批条数上限 u32 LE | 全局基准 f64 LE
  批：ver(u8) | cnt（ver=1 时 1 字节、ver=2 时 2 字节、ver=3 时 4 字节，小端）|
      w(f64 LE) | seq(u16 LE) | cnt 个 f64 LE 取值

pack() 按给定批次序列重新编号并拼字节；corpus() 直接返回一段按种子生成的语料。
"""
import array
import base64
import random
import struct
import zlib

CAP = 512
HDR = 16
_F64 = struct.Struct("<d")
SIZES = {"4k": 4096, "400k": 400 * 1024, "1m": 1 << 20, "4m": 4 << 20}
CASES = ("uniform", "skew", "single", "empty", "extreme", "cancel",
         "subnormal", "vermix", "badseq")
LENS = {1: 1, 2: 2, 3: 4}


def _lw(ver):
    return LENS.get(ver, 1)


def batch(ver, cnt, w, seq, vals):
    lw = _lw(ver)
    return (bytes([ver & 0xFF]) + (cnt & 0xFFFF).to_bytes(lw, "little")
            + _F64.pack(w) + struct.pack("<H", seq & 0xFFFF)
            + array.array("d", vals).tobytes())


def pack(batches, base=1.0):
    """batches: [(ver, w, [取值...]), ...]；返回 (字节串, 说明)。"""
    parts = [struct.pack("<IId", len(batches), CAP, base)]
    meta_b = []
    codes = []
    starts = []
    off = HDR
    prev_ver = 0
    seq_next = {}
    n = 0
    for ver, w, vals in batches:
        seq = seq_next.get(ver, 1)
        blob = batch(ver, len(vals), w, seq, vals)
        starts.append(off)
        parts.append(blob)
        off += len(blob)
        n += 1
        if ver == prev_ver and ver in seq_next and seq != seq_next[ver]:
            codes.append(46006)
            continue
        meta_b.append((ver, len(vals), w, seq, tuple(vals)))
        seq_next[ver] = seq + 1
        prev_ver = ver
    return b"".join(parts), {"batches": meta_b, "base": base, "codes": codes,
                             "starts": starts,
                             "values": sum(b[1] for b in meta_b)}


def _vals(case, rnd, cnt, n):
    if case == "extreme":
        pool = (1e300, -1e300, 5e299, -5e299, 1e-300, -1e-300)
        return [pool[(n + i) % 6] for i in range(cnt)]
    if case == "cancel":
        pool = (1e16, 1.0, -1e16, 3.0, -1.0, 1e-16)
        return [pool[(n + i) % 6] for i in range(cnt)]
    if case == "subnormal":
        pool = (5e-324, -5e-324, 1e-320, -1e-320, 2.5e-323, 0.0)
        return [pool[(n + i) % 6] for i in range(cnt)]
    return [rnd.uniform(-4.0, 4.0) for _ in range(cnt)]


def corpus(case="uniform", seed=7, size="4k"):
    """按种子生成一段分批结果。size 取 4k / 400k / 1m / 4m。"""
    if case not in CASES:
        raise ValueError(case)
    if case == "empty":
        return pack([])[0], {"batches": [], "base": 1.0, "codes": [],
                             "starts": [], "values": 0}
    budget = SIZES[size]
    rnd = random.Random(seed)
    cnt = 32 if size == "4k" else CAP
    if case == "single":
        cnt = 16
    batches = []
    off = HDR
    n = 0
    while off < budget:
        if case == "vermix":
            ver = 1 + (n % 3)
        elif case == "badseq":
            ver = 1 + (n // 4) % 2
        else:
            ver = 1 + (n % 2)
        w = 1.0 + 0.5 * (n % 4)
        if case == "skew":
            w = (1e-12, 1.0, 1e6, 1e12, 0.5)[n % 5]
        cap = (1 << (8 * _lw(ver))) - 1
        vals = _vals(case, rnd, min(cnt, cap), n)
        batches.append((ver, w, vals))
        off += 1 + _lw(ver) + 8 + 2 + min(cnt, cap) * 8
        n += 1
        if case == "single" and n == 4:
            break
    data, meta = pack(batches)
    if case == "badseq":
        meta["codes"] = [46006] * 0
    return data, meta


def split(data, mode="whole", seed=7, k=2, starts=None):
    """切分方式：whole / byte / half / random / fields。"""
    n = len(data)
    if mode == "whole":
        return [data]
    if mode == "byte":
        return [data[i:i + 1] for i in range(n)] or [b""]
    if mode == "half":
        cuts = [n // 2, n // 2 + max(1, n // 6)]
    elif mode == "random":
        rnd = random.Random(seed)
        m = min(k, max(n - 1, 0))
        cuts = sorted(rnd.sample(range(1, n), m)) if n > 1 else []
    elif mode == "fields":
        cuts = sorted({p + d for p in (starts or []) for d in (1, 2, 3, 8, 9, 10, 11)
                       if 0 < p + d < n})
    else:
        raise ValueError(mode)
    out = []
    prev = 0
    for c in list(cuts) + [n]:
        if c > prev:
            out.append(data[prev:c])
        prev = c
    return out or [b""]


_REF_BLOB = "eNqtV81u20YQvvMptjyRkayKkmO4gm2gKFL0UBQFAuQiGAJJrSTCNKmSK7KBYcAxUDQJiriX/iAJit4SBGjTQy+FVfRhYtnOya/QmV1yRYorKUWqg7Q7fzs7883sSNf12dmr69fns7PTq29ezH7/5erJHzfTp29Pvp/99tP149PLJy+v/3n25uQBUk6mV3++nj3+9Wb68PL5q9mDpxfn5xd//3D56K+3355dTH+efffjzfTRm5NTXdc173AcRowc2myUr2MWTVymab1PtzbJbrZt3OU/hr7T103tk4+/BM5tq6V9fueLu7A8sjrEqpNWh7TqpN0hm8eapvXpgPT81EhoVCfjiCZmRyPw8QYESMQLCGoLGn4iyiaRIHZBYD8XRtXV0ighxDOqlR0f0QGNaOBSwx1NgoM482A8smMKbjf5buTA0rnPqB1F9n3D5MTEmQwU5IDSvlT0U1haQhwulK/dgEkRLtEQ65h+JemOcECyDryx5A3DuX6Cq0wIb9kTB0mDvYB+jdJHx5zCQmb7BRXmhofjwj6l3nDEioQFgSCx/VgeEDhy6YZ9ioyuiPMgjAgPKSZGxHaeGmQ6kjGn5/kU0QfLZZbIRcMej2nQNxyzwgRdnwbGyDFR29qqqhdCi/BtTIKx7R70BlF4CGp1sm12m/tKLSUIFA4EkByDH7GHQTMJ3hW3H+yK33wPHmJVNbxgoPaTw9X2QPSe7U/onSgKI2Nzq9m8rT48B61V4bphwLxgQpcGul31gCNuQ2UNFDlzR5mg9/TEer+Uq/0RNTFyluWW12mpE2EZqaOcFbhFaqhWI1ZzlU87XF7tlTIW8/7gBayBuOwh6GKw1rU64tT9OtF9jzGf6lUf02XQFrpKfIvGkzXyop6+85leJ6j90XLttZWBrUH2iYVAYWqwZCrtW2EAsV+FFPXzqmtCuDF2AEx4gMy1tlorbKWF8k2xdlOxWlu1BftttX2Oxt15t7aDfv7eyYaNNMwKHJzT+JO39swtVZCRv1wzzssLN2rQZ88PBvcW2eYmYQkRghtB3TZXdoG27Bhc2PpvxZBbqSar+AyuNYXP9ZI2kpUrSmDBbnfe0WK50IT+Yn30qc+P7nbKdPS9ttggERuY8QShlhShJgkby8FXSiVCYdNcGsy2tiTDBuZ1A90zMdP/a+/H7Kt1RCbh6HeL/JBgOd4iRgJf+JaWL4q2xJxTI8PFANtObHCmSfZ2+W6oaBRiLIIECVmICMRj0Zr6PnPVYa7GbZRdzMaw8oVZCy8mJrAaSVWuC670PVX4nkoHMlPgRcusGFR7X1Ce63EzJVE5JrJyWYrpUAVsTPEez3H1UJgiayrAlDof4Z0QH9wqqudzL3xrqxFZmi95n8UhVq7BTV5Ihf8RK0awlJUyhsETY3URg0ySsz8fR7pjM3dEY70Dh8NjnqBxvsP4AUGYBELKYMcNwYaxeulyemQzL+QM8iH6AndLmXi4ssbcaII+vxCI+V7MeJOPzWPtX+xUbgI="


def _load_reference():
    src = zlib.decompress(base64.b64decode(_REF_BLOB)).decode("utf-8")
    ns = {"__name__": "media_reference"}
    exec(compile(src, "<reference>", "exec"), ns)
    return ns["reference"]


reference = _load_reference()
