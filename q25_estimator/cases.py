"""分块统计语料（按种子生成）。

线格式（字节流，可任意切分）：
  头 16 字节：键个数 KEYS(u32 LE) | 块数(u32 LE) | 每块条数上限(u32 LE) | 保留(u32 LE)
  块：key(u16 LE) | cnt(u16 LE) | w(f64 LE) | c(f64 LE) | s(f64 LE) |
      cnt 个 f64 LE 的无量纲偏差 u
  第 i 个取值 = c + s * u（实数运算）。

corpus() 返回 (字节串, 说明)；说明里带每块 (key, cnt, w, c, s, u 元组)、被跳过的块、
预期错误码序列与块起始偏移。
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
         "nearconst", "tiny")
KEYS = 64


def block(key, cnt, w, c, s, us):
    return (struct.pack("<HH", key, cnt) + _F64.pack(w) + _F64.pack(c)
            + _F64.pack(s) + array.array("d", us).tobytes())


def _shape(case):
    """返回 (c 池, w 池)；同一块里中心值与偏差量级之比不超过 1e3。"""
    if case == "skew":
        return ((1e6, -1e6, 1e3, 1e-3), (1e-12, 1.0, 1e6, 1e12))
    if case == "extreme":
        return ((1e150, -1e150, 5e149), (1.0, 3.0))
    if case == "cancel":
        return ((1e6, -1e6), (1.0, 0.5))
    if case == "nearconst":
        return ((1e6,), (1.0, 0.25))
    if case == "tiny":
        return ((1e-300, -1e-300), (1.0, 2.0))
    return ((0.0, 1.0, -1.0), (1.0, 2.0, 0.5))


def corpus(case="uniform", seed=7, size="4k"):
    """按种子生成一段分块统计流。size 取 4k / 400k / 1m / 4m。"""
    if case not in CASES:
        raise ValueError(case)
    head = struct.pack("<IIII", KEYS, 0, CAP, 0)
    if case == "empty":
        return head, {"blocks": [], "codes": [], "starts": []}
    budget = SIZES[size]
    rnd = random.Random(seed)
    cp, wp = _shape(case)
    cnt = 32 if size == "4k" else CAP
    parts = []
    blocks = []
    codes = []
    starts = []
    off = HDR
    n = 0
    while off < budget:
        key = (n * 7) % KEYS
        c = cp[n % len(cp)]
        s = (abs(c) * 1e-3) if c != 0.0 else 1.0
        w = wp[n % len(wp)]
        us = [rnd.uniform(-1.0, 1.0) for _ in range(cnt)]
        blob = block(key, cnt, w, c, s, us)
        starts.append(off)
        parts.append(blob)
        off += len(blob)
        n += 1
        blocks.append((key, cnt, w, c, s, tuple(us)))
        if case == "single" and len(blocks) == 3:
            break
    return head + b"".join(parts), {"blocks": blocks, "codes": codes, "starts": starts}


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
        cuts = sorted({p + d for p in (starts or []) for d in (1, 2, 3, 9, 10, 11, 17, 18, 25)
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


_REF_BLOB = "eNqtF21LI0f4e37FdD/t6pomMYoE76CUK5RCKVzpUUKQdXdyhsRNnN01SnvgnXdcLXp+uJ53aC21YFuk1bQch9Uc/phmN/rJv9DnmdmXJLvxBRqS3Znn/XXmiSRJ7ubB+dGpu/mk++w39/Cn7ovWZXu7c7zi/bHnvfj9/GwH1p3jA3dzy11pX7bXvaNNb3ffB6603dZfF883uoevz4/2L3447G4/dd+/dNc2Ou3W+eHeZfs778cD9/G2t/bPxfPNTvuNu7512V77d+WJJEmpynyjzmwyr9lzwdqymaPbqdTMJ5N5csffpu/zlyxNG5KS+uze1/cBNZlPffzRF7CYyOZSqZRBy2SmTKkhW7ZKqnRZJfBtKoUUgQ9o89bXwF5v56231QqNJbK3uwoOqKRz/Kd7tqoSt3XinvyqEu/1z2Bx9+Tvzsn6xZt3sAbY7p73qqVAFLrfv/NWHndO991nq93Tp96rt533L72dM2/jF9831PqgqpJ5Bx6WDo8F+JlV7lRRAgMtqVSEV0mQmoB4UCWjpMn3Gmyb5EOA860B22UyhtIEGgHarCUbCt8zFKsLXKWM6LuECdfxUwa0zECcZihkZITkkIgBTSadIbRmUVyE1AtoJDxGSDmEoQLNCOT7rIUYC5gPbLJsgC4mVCkIyIKeMaIJYwf8R9semDxSwK8BuaESFsZrlGQF2wy17ArUCg0yrARpjyEKtw0/+ATBH3AKCeepZkZ2BuEPsFaDUc2I8KAIzMd6TlsLzJYhIpDCqrAf43yV8N4UJAlHvHCY0TJl1NSprM85ZtXy/Z11MM+zyzbVGNOWZaG2UbeQWaznNMh1sMMghBvdtMN1E1ZZ3xq9xzKrBw7MIb3TQ/OwHsmxqpVGtEH453WT8t1isrF63aCopSjSUq4zwl0kFVMsrCiCkDMTlHFwBBVSTLtiOjQEgrI0XbKpaYiIKSGmOVepUfIlc2i/CBDuBwvs70f56Bo1ZZCrQF1jiKdJdjJOx5VDGqsxjB98/4BzzIamV2fKrD4Pp9ynkoomqyhYKWZKMWZUOAq5mEwyDIMiZ8n0HaED3nhiKsnGMa0CTn6l1Rx6j7E6k/MTmcyEEqPl2ftG9E2BFGVIt0oGH0oJqh9J1ERdcAwvajXOXyzx3M5gXplmPqQysimloYy8VYARFIVKSNAi/fBH8XD5ZZ+NYWKVMpj78ZvlHiv9Ntn3E4hs8VD3ds3/5Eb2Zm7kpm5ZwtjCTrkI3CXyLZH9NZ7ZJTI9TabihSTOmYgwN8A4PowRDyWcCvp6JegSYMwndop+DVc2l8hmXcOWy1zVl7mphAwZNDGpQcNm/IaFLPBWSE6ELwabNF4FtNYjjAcaRMKMdL2s3BWymuJaVAj0a5N8gGMJX0FV8YuuYpavlT+e5Dbih3Naaa3R4Ac2bJREMr9R0NERMsVFwhKs9UeaRKagicaRnkvgxNkhhiT0Va+UeOB677+btGj8GonHJN5+eH0GAQoasD9IwRWRpG+RK4QuK9zMTKe/GwT/YP0btMbNKhb64RiQJEMcrCUHa8npraUQMDa8uhIvrXy//4xi68v8j0BTJTpMgSpx+mlwyuI3UqkI5OBQKYgpbvMDEcV6iUZHnwF+fERIJwwJcWq0iF+VuM+V+i/PPv7or4xgDVjg7MHFOF52wkiBycaNxcDf5e1RuMFVgrdF3SrEUsoziuUVq66gynlcSMXiw10kIDFJk/7fFWo7zIR5Qq87po339xJ4wkeCJRwJosgNTARSUxBnhhCHg0I0Xg8ICEeG3hEb+PiZA2D+fpT6D1qX8vk="


def _load_reference():
    src = zlib.decompress(base64.b64decode(_REF_BLOB)).decode("utf-8")
    ns = {"__name__": "media_reference"}
    exec(compile(src, "<reference>", "exec"), ns)
    return ns["reference"]


reference = _load_reference()
