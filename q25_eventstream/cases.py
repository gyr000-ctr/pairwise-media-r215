"""事件流语料（按种子生成）。

线格式（字节流，可任意切分）：
  一条记录 = ver(u8) | kind(u8) | seq(u16 LE) | len（ver=1 时 1 字节、ver=2 时
  2 字节、ver=3 时 4 字节，均小端） | crc(u8) | len 个载荷字节
  crc 为载荷全部字节之和取低 8 位。
  kind=1 载荷恰好 4 字节（小端 i32）；kind=2 恰好 8 字节（小端 f64）；
  kind=3 载荷 12..3584 字节、前 8 字节为 f64；kind=4 载荷 24..3584 字节、
  偏移 8 处的 8 字节为 f64。

corpus() 返回 (字节串, 说明)；说明里带被接受的记录（(ver, kind, seq, 载荷长度,
取值)）、被跳过的记录、预期错误码序列与记录起始偏移。
"""
import array
import base64
import random
import struct
import zlib

_F64 = struct.Struct("<d")
SIZES = {"4k": 4096, "400k": 400 * 1024, "1m": 1 << 20, "4m": 4 << 20}
LIMIT = 3584
CASES = ("fixed", "var", "wide", "mixed", "single", "empty", "extreme",
         "cancel", "subnormal", "vermix", "badseq")
LENS = {1: 1, 2: 2, 3: 4}


def _lw(ver):
    return LENS.get(ver, 1)


def record(ver, kind, seq, payload, crc_delta=0):
    """按线格式拼一条记录。"""
    lw = _lw(ver)
    crc = (sum(payload[:32]) + crc_delta) & 0xFF
    head = (bytes([ver & 0xFF, kind & 0xFF]) + struct.pack("<H", seq & 0xFFFF)
            + len(payload).to_bytes(lw, "little") + bytes([crc]))
    return head + payload


def payload_of(kind, val, size):
    if kind == 1:
        return struct.pack("<i", int(val))
    if kind == 2:
        return struct.pack("<d", val)
    if kind == 3:
        return struct.pack("<d", val) + b"\xa5" * (size - 8)
    return b"\x00" * 8 + struct.pack("<d", val) + b"\x5a" * (size - 16)


def _value_of(kind, val):
    return float(int(val)) if kind == 1 else float(val)


def _pool(case, f, i):
    if case == "extreme":
        return (1e300, -1e300, 5e299, -5e299, 1e-300)[(f + i) % 5]
    if case == "cancel":
        return (1e16, 1.0, -1e16, 3.0, -1e-16)[(f + i) % 5]
    if case == "subnormal":
        return (5e-324, -5e-324, 1e-320, -1e-320)[(f + i) % 4]
    return None


def corpus(case="mixed", seed=7, size="4k"):
    """按种子生成一段事件流。size 取 4k / 400k / 1m / 4m。"""
    if case not in CASES:
        raise ValueError(case)
    budget = SIZES[size]
    rnd = random.Random(seed)
    if case == "empty":
        return b"", {"records": [], "codes": [], "starts": [], "values": 0}
    small = size == "4k"
    parts = []
    recs = []
    codes = []
    starts = []
    off = 0
    n = 0
    prev_ver = 0
    seq_next = {}
    while off < budget:
        if case == "vermix":
            ver = 1 + (n % 3)
        elif case == "fixed":
            ver = 1
        elif case == "badseq":
            ver = 1 + (n // 4) % 2
        elif case in ("var", "wide"):
            ver = 1 + (n % 2)
        else:
            ver = 1 + (n % 3)
        if case == "fixed":
            kind = 1
            plen = 4
        elif case == "var":
            kind = 3
            plen = 12 if small else 1024 + (n * 37) % 2048
        elif case == "wide":
            kind = 4
            plen = 24 if small else 2048 + (n * 53) % 1536
        else:
            kind = 1 + (n % 4)
            if small:
                plen = (4, 8, 12, 24)[n % 4]
            else:
                plen = (4, 8, 1024 + (n * 37) % 2048, 2048 + (n * 53) % 1536)[n % 4]
        cap = (1 << (8 * _lw(ver))) - 1
        if plen > cap:
            plen = cap
        v = _pool(case, n, 0) if kind != 1 else None
        if v is None:
            v = rnd.randrange(-1000, 1000) if kind == 1 else rnd.uniform(-4.0, 4.0)
        payload = payload_of(kind, v, plen)
        seq = seq_next.get(ver, 1)
        if case == "badseq" and n % 5 == 4 and ver == prev_ver:
            seq = seq_next.get(ver, 1) + 1
        blob = record(ver, kind, seq, payload)
        starts.append(off)
        parts.append(blob)
        off += len(blob)
        n += 1
        if ver == prev_ver and ver in seq_next and seq != seq_next[ver]:
            codes.append(44006)
            continue
        recs.append((ver, kind, seq, len(payload), _value_of(kind, v)))
        seq_next[ver] = seq + 1
        prev_ver = ver
        if case == "single" and len(recs) == 12:
            break
    data = b"".join(parts)
    return data, {"records": recs, "codes": codes, "starts": starts,
                  "values": len(recs)}


def split(data, mode="whole", seed=7, k=2, starts=None):
    """切分方式：whole / byte / half / random / fields。"""
    n = len(data)
    if mode == "whole":
        return [data]
    if mode == "byte":
        return [data[i:i + 1] for i in range(n)] or [b""]
    if mode == "half":
        cuts = [n // 2, n // 2 + max(1, n // 5)]
    elif mode == "random":
        rnd = random.Random(seed)
        m = min(k, max(n - 1, 0))
        cuts = sorted(rnd.sample(range(1, n), m)) if n > 1 else []
    elif mode == "fields":
        cuts = sorted({p + d for p in (starts or []) for d in (1, 2, 3, 4, 5, 6, 7, 8, 9)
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


_REF_BLOB = "eNqlVs1v40QUv/uvePiAbDWNYsetKivZG5UqLVyWWwiRk0yIVcc2tpPtqlTarRbtFqEtFz5UEFfQiq8LB9Qg/hiatnvqv8B7M7Zjx5MUxChyZt7nb968efNUVV2cv7799XJxfnrz6Q+LX76/efXb3fzizdMvFj9/ffvZ6fWrH2//+vbm4vn1788W8/Obs5fX3/10N8fv68Wzi6vLy6s/v7w+++PNi/Or+TeLz7+6m5/9/fRUVVXFnYRBlMDEScbZPE6i6SBRlN7+rgXtdFl/xP80tTVUdaV30DQlLBdZD9957xGyjg0bjBqYNpg1aNpgnSgPD949eB9ZzZ09S1GUIRtBz3uszVhUgzBiM91WAIc7AiSB6wOZEjQaEUumkSB2UKCbCZPqZmmSEOIp1cjcx2MnZNqh6w8Rgsf8JQSigR8kZFmjjeAuamDpFQ+W1Wjs5FjQBjwAvlOpZLNkv90GoyLWyA0h2wLmxYyrmquq5mbVvQ2qTbmqYUKrLQys6BalTEsmJSIasRGLmD9g2mA89Q/jNF7h2EHBNjT4atzHaf9Jwpwocp5oOid6j5Fo8CkdfzYXiNNFzD7OjYhtpotBNMjn8aEb5ouP8ASzeTRdKoyZM5SAoEzpCfeNzGPPZ0dk5PiEU5IgcTzi11PXwSQsLI+CpTJhj3HVadQg/Yk0nDhHRfQ+wYjzJZsxP1kuB8GQMztCd4QOeGwpM0WQl4dJzH7OWNKz9BTHgJbLLHEodScMmT/U+nqFiboIWBv39ZWcLQ4Rt3G/k+5ydfATLt14CvVGZy3YgS1UlDscBH7i+lNWYaZJg1CMKhSRRMgzu/AJoJtOswutFuxVkaQ55vpJfRQFkx4/J9KwbIvj6tZA9dwk8Zha1RZJSdJCVhJySQqWNzhc3pqVEFG00/pUrnwSA3RDjYoAXd6NatXyKJVGMASEKzkYeJ4H7eVdymiINL9OH0gtZYM06JjeaucavOTba7UKG92VRYv46/caZ6lPC/km06pCUZDyswpnkjcuzGtj478lbmaleljFQlYcxaJWyi15gbsXRbFKmNWI8Z1tywBm225Jq0v1EbgXCe14a9UTeiE6OmlK0FEwUKWvyMoJBoQKirFrS4O1pvplDvnJ2/86hhpBeRsaR/v7OqUx1gJb2Zh6lLqWrvzPoMk7i7xCo6GRFziJRg1cfeqHzuCwR6WNhwffJx2LdxkE84otB+ADI2kiig6obVxnWrm//mwwsVcxQXdCPMhbMFsNhNOPNc7U4UGbr2a67BDw/cakEaKwDYleMSZHmmvOMi1uogww7RaSEpWahA9RUaMiJ7KE8oQ/QvgmUYCV1fcs7vC4b4PRlV6LtPUUrUUVbN5yVCpY2n2gTfHW4qcik7YkFb+l6gy8WqN6WabQU+FXWZ/caY95rApvqp26xTeWQ0SCwIqEeDrBZXb0dBJIxLAiEb+1kheVhw85/B/lRCyQICZI4TcRCZ4bJ/wRiPUT5R8BLFA7"


def _load_reference():
    src = zlib.decompress(base64.b64decode(_REF_BLOB)).decode("utf-8")
    ns = {"__name__": "media_reference"}
    exec(compile(src, "<reference>", "exec"), ns)
    return ns["reference"]


reference = _load_reference()
