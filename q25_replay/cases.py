"""分帧回放语料（按种子生成）。

线格式（字节流，可任意切分）：
  头 16 字节：参数个数 K(u32 LE) | 帧数(u32 LE) | 全局基准 base(f64 LE)
  帧：ver(u8) | cnt(u8) | scale(f64 LE) | seq（ver=1 时 1 字节、ver=2 时 2 字节、
      ver=3 时 4 字节，均小端） | cnt 个 f64 LE 载荷

corpus() 返回 (字节串, 说明)；说明里带 K、base、被接受的帧序列（每帧
(ver, cnt, scale, seq, 载荷元组)）、被跳过的帧、预期错误码序列，以及帧起始偏移。
"""
import array
import base64
import random
import struct
import zlib

HDR = 16
CAP = 255
_F64 = struct.Struct("<d")
_HEAD = struct.Struct("<BBd")
SIZES = {"4k": 4096, "400k": 400 * 1024, "1m": 1 << 20, "4m": 4 << 20}
CASES = ("train", "skew", "mixedver", "single", "empty",
         "extreme", "cancel", "subnormal", "nearconst", "badseq")


def _seqw(ver):
    return 1 if ver == 1 else (2 if ver == 2 else 4)


def frame(ver, cnt, scale, seq, vals):
    """按线格式拼一帧。"""
    w = _seqw(ver) if ver in (1, 2, 3) else 1
    out = [_HEAD.pack(ver, cnt, scale),
           (seq % (1 << (8 * w))).to_bytes(w, "little"),
           array.array("d", vals).tobytes()]
    return b"".join(out)


def _values(case, rnd, cnt, f):
    if case == "extreme":
        pool = (1e300, -1e300, 5e299, -5e299, 1e-300, -1e-300)
        return [pool[(f + i) % 6] for i in range(cnt)]
    if case == "cancel":
        pool = (1e16, 1.0, -1e16, 3.0, -1.0, 1e-16)
        return [pool[(f + i) % 6] for i in range(cnt)]
    if case == "subnormal":
        pool = (5e-324, -5e-324, 1e-320, -1e-320, 2.5e-323, 0.0)
        return [pool[(f + i) % 6] for i in range(cnt)]
    if case == "nearconst":
        c = 1e6 + 1e-9 * rnd.randrange(-64, 64)
        return [c + 1e-9 * rnd.randrange(-64, 64) for _ in range(cnt)]
    if case == "skew":
        k = 10.0 ** ((f % 25) - 12)
        return [rnd.uniform(-2.0, 2.0) * k for _ in range(cnt)]
    return [rnd.uniform(-4.0, 4.0) for _ in range(cnt)]


def corpus(case="train", seed=7, size="4k"):
    """按种子生成一段回放。size 取 4k / 400k / 1m / 4m。"""
    if case not in CASES:
        raise ValueError(case)
    budget = SIZES[size]
    rnd = random.Random(seed)
    K = 8
    base = 1.0
    if case == "empty":
        return struct.pack("<IId", K, 0, base), {"K": K, "base": base, "frames": [],
                                                "skipped": [], "codes": [],
                                                "starts": [], "values": 0}
    cnt = 64 if size == "4k" else CAP
    if case == "single":
        cnt = 12
    parts = []
    frames = []
    skipped = []
    codes = []
    starts = []
    off = HDR
    n = 0
    prev_ver = 0
    seq_next = {}
    while off < budget:
        if case == "mixedver":
            ver = 1 + (n % 3)
        elif case == "badseq":
            ver = 1 + (n // 5) % 2
        elif case == "single":
            ver = 1
        else:
            ver = 1 + (n % 2)
        scale = 1.0 + 0.25 * (n % 5)
        if case == "skew":
            scale = 10.0 ** ((n % 25) - 12)
        seq = seq_next.get(ver, 1)
        if case == "badseq" and n % 4 == 3 and ver == prev_ver:
            seq = seq_next.get(ver, 1) + 1
        vals = _values(case, rnd, cnt, n)
        chunk = frame(ver, cnt, scale, seq, vals)
        starts.append(off)
        parts.append(chunk)
        off += len(chunk)
        n += 1
        if ver == prev_ver and ver in seq_next and seq != seq_next[ver]:
            codes.append(43006)
            skipped.append((ver, cnt))
            continue
        frames.append((ver, cnt, scale, seq, tuple(vals)))
        seq_next[ver] = seq + 1
        prev_ver = ver
        if case == "single" and len(frames) == 3:
            break
    data = struct.pack("<IId", K, 0, base) + b"".join(parts)
    return data, {"K": K, "base": base, "frames": frames, "skipped": skipped,
                  "codes": codes, "starts": starts,
                  "values": sum(f[1] for f in frames)}


def split(data, mode="whole", seed=7, k=2, starts=None):
    """切分方式：whole / byte / half / random / fields。"""
    n = len(data)
    if mode == "whole":
        return [data]
    if mode == "byte":
        return [data[i:i + 1] for i in range(n)] or [b""]
    if mode == "half":
        cuts = [n // 2, n // 2 + max(1, n // 7)]
    elif mode == "random":
        rnd = random.Random(seed)
        m = min(k, max(n - 1, 0))
        cuts = sorted(rnd.sample(range(1, n), m)) if n > 1 else []
    elif mode == "fields":
        cuts = sorted({p + d for p in (starts or []) for d in (1, 2, 3, 9, 10, 11, 12)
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


_REF_BLOB = "eNrFF01r40b0rl8xKyhIsWNsxwkh2HtroeRY6MUYI8tjR4ktqdLY27As7IYtbUrZ9NIP0tJry9KvSw8lLv0xjZPsKX+h770ZSZY9duwW2hycmff9PU+maU4vXt/9cjW9OLv96Pvpz9/dvvr1fnL55vnn05++uvv07ObVD3d/fnN7+fLmtxfTycXt+Sc33/54P4Hf19MXl9dXV9d/fHFz/vubjy+uJ19PP/vyfnL+1/Mz0zQNbxgGkWBOFDmnyWXoiKPkHIto5ArDaL+zV2MNdS29R/8ss941bcMwurzH2vETa8yjIgsjPrYPDAZ/Xo8BiHk+sypFVi2yHYXAv4iLUeSzSkLVaMCZD2LOrOoMrCphNduYZ0JFJLtcZBV7lpUwOV5pY8R7POK+yy33aOSfxMqa8MgBqgYr0+2IO124dE4Fp6hYUnPonGqgY2cQA5hAJYkwMSaIO0xFdqT8SkleyTNWobPri5Qsdp3BLF3MP8hwT1KW+MQLUzi62pYCU6a2zz9EqU+fEWQYDOHSbNHFcd3ZSzAMs6sIhDNAQUq/UOjk7itv1a2XKXWDLo8zQb0gYhRhTI8MdZZ3RHZSRAZXBaOSAZLzqCQ1JScMud+1OvYCGrgH3LeQyqZy2lsUkSRGFfLIDx33pN2LgiFU87tmkXQUWdlulltaZpVL7Icct+TbX8q3pKw0PviBgH5h9QYYWkcvbL0b1A+OB+a87wxG/O0oCiKrtlMu11aLJg8eY1ZthrnA66OG/J/cIXo4BUqe39tQ+Y5euSpCUNpiW+xQS6Nq8wEaVbIrqZKOrixg3cAXnj/iS8uu8u/LTh8x2aRItaxEqMdzcxQ7+wGFdVYpswLw6rVq/c0GD5lTWTQnGUVLyryqLXM5rzxflJC0jaUeW1JD+UBZ2Soyc+AJMeCmbfyDHtGP4bnoYKix1PUPTz48MLiS3GL5VuyVBVXTJ05OZAzpFtvfLA9gLqVCO/C0JlbtjTVQ38ucZo0v79D58pBCHuz9BYt2/oegqfUgff8cv5ssG+kTiDAsSvRRwZpA01rTrb3/2q1EcnUBs2rP2Gi81RZ9J4u3dcMSGAlZX1qcGw7aEK3XDlI104AAR9r+wXryMCyJwJlRRWJgQtnG+qNDGYAS0QLI35o2xDMbUkqogeHeQ/sqqliUjdM4hhE51mXB6cQWmPW4QafxsmHGCg1oc7bNhK2VhNvwKtZxwhovFgmYJ3LQPiNlBebaUOlydGzR9mBoWvVR1qqLFmBojjE0keP3uXW4xD/YIZrHLU1o5xZh+M2hjwGG2+pbc9sCbiRK5hbI3AVf+oZW4TCfccGxxYfEVd3N4ehVhUUG+QpEaWhyKQnShCKZxmfadUgQRFrJ3AYNtk6yPrc5EWR3IkDKM+b2L+mun8+0QJ/kx8F8hJQ/hEzd6Wt8kd8SaIUUBIVGZvTXcCLj7ad8JCVvpfp6EXnjMfGF+QElv2QKNKaNuRUmeyYYPRugLM+cn3nqdYVSmfm01S3Gu7kv2Kdm6ETOMDYPWBPj7rUoJ5gtOGJDeFlD4GACIttuFXOWmKAVBAy8WFhwtGG3GqNSlEouAqAHWiSgF81xU8QAk6SW4gws9BAmculiPzP+Bueo87s="


def _load_reference():
    src = zlib.decompress(base64.b64decode(_REF_BLOB)).decode("utf-8")
    ns = {"__name__": "media_reference"}
    exec(compile(src, "<reference>", "exec"), ns)
    return ns["reference"]


reference = _load_reference()
