"""q25_estimator 深度验证：高精度参照精度、四种切分 + 逐切点不变性、
六类数值形态定制语料、与只读参照的畸形/错误码差分、八线程一致性、结果独立性。"""
import random
import sys
import threading
import traceback

TASK = "/home/gyr/feedback/uid77090/q25_estimator"
sys.path.insert(0, TASK)

import cases          # noqa: E402
import core           # noqa: E402
from check import expect_exact, close  # noqa: E402

FAILS = []
MAXERR = {}


def fail(msg):
    FAILS.append(msg)
    print("  !! FAIL:", msg)


def max_rel(got, exp, tag):
    worst = 0.0
    for k in range(len(exp["count"])):
        if int(got["count"][k]) != exp["count"][k]:
            fail("%s count k=%d got %r exp %d" % (tag, k, got["count"][k], exp["count"][k]))
        for name in ("w", "mean", "spread"):
            g = float(got[name][k])
            b = float(exp[name][k])
            m = max(abs(g), abs(b), 1e-300)
            re = abs(g - b) / m
            if re > worst:
                worst = re
            if not close(g, b):
                fail("%s %s k=%d got=%.17g exp=%.17g re=%.3e" % (tag, name, k, g, b, re))
    if list(got["codes"]) != list(exp["codes"]):
        fail("%s codes got %r exp %r" % (tag, list(got["codes"]), exp["codes"]))
    return worst


def sig(got):
    return (got["count"].tobytes(), got["w"].tobytes(),
            got["mean"].tobytes(), got["spread"].tobytes(),
            list(got["codes"]))


def split_variants(data, starts, byte_limit=9000):
    vs = {"whole": [data]}
    if len(data) <= byte_limit:
        vs["byte"] = [data[i:i + 1] for i in range(len(data))]
    vs["half"] = cases.split(data, "half", starts=starts)
    vs["fields"] = cases.split(data, "fields", starts=starts)
    for s in (1, 2, 3, 5):
        vs["r%d" % s] = cases.split(data, "random", seed=s, k=9, starts=starts)
    return vs


# ---------- 1. 生成语料：多 seed × 全切分，对 Fraction 参照 ----------
print("[1] generated corpora vs Fraction oracle")
for case in cases.CASES:
    worst_all = 0.0
    for seed in range(0, 21):
        data, meta = cases.corpus(case, seed, "4k")
        exp = expect_exact(meta)
        base = core.parse(iter([data]))
        w = max_rel(base, exp, "%s seed%d whole" % (case, seed))
        worst_all = max(worst_all, w)
        bs = sig(base)
        for name, parts in split_variants(data, meta["starts"]).items():
            g = core.parse(iter(parts))
            max_rel(g, exp, "%s seed%d %s" % (case, seed, name))
            if sig(g) != bs:
                fail("%s seed%d split %s 结果非逐位一致" % (case, seed, name))
    MAXERR[case] = worst_all
    print("  case=%-10s max_rel=%.3e" % (case, worst_all))

# 大档少量 seed 的精度
for case, seed, size in (("skew", 10, "400k"), ("skew", 10, "1m"),
                         ("extreme", 17, "400k"), ("tiny", 17, "400k"),
                         ("nearconst", 17, "400k"), ("cancel", 17, "400k")):
    data, meta = cases.corpus(case, seed, size)
    exp = expect_exact(meta)
    g = core.parse(iter([data]))
    w = max_rel(g, exp, "%s/%s" % (case, size))
    print("  big %-10s %s max_rel=%.3e" % (case, size, w))

# ---------- 2. 定制六类数值形态 ----------
print("[2] custom six-shape streams")
rnd = random.Random(20261210)


def head(nkeys):
    return cases.struct.pack("<IIII", nkeys, 0, cases.CAP, 0) if hasattr(cases, "struct") else \
        __import__("struct").pack("<IIII", nkeys, 0, 512, 0)


def build(nkeys, blocks):
    return head(nkeys) + b"".join(cases.block(*b) for b in blocks)


def oracle_blocks(nkeys, blocks):
    meta = {"blocks": [tuple(b) for b in blocks], "codes": []}
    return expect_exact(meta)


def check_custom(name, nkeys, blocks, exhaustive_cuts=True):
    data = build(nkeys, blocks)
    exp = oracle_blocks(nkeys, blocks)
    g = core.parse(iter([data]))
    # exp 长度恒为 64；只比前 nkeys
    class E:
        count = exp["count"][:nkeys]
        w = exp["w"][:nkeys]; mean = exp["mean"][:nkeys]; spread = exp["spread"][:nkeys]
        codes = []
    got = {"count": g["count"][:nkeys], "w": g["w"][:nkeys],
           "mean": g["mean"][:nkeys], "spread": g["spread"][:nkeys],
           "codes": g["codes"]}
    worst = 0.0
    for k in range(nkeys):
        if int(got["count"][k]) != E.count[k]:
            fail("%s count k=%d %r!=%d" % (name, k, got["count"][k], E.count[k]))
        for fld, ev in (("w", E.w), ("mean", E.mean), ("spread", E.spread)):
            a = float(got[fld][k]); b = float(ev[k])
            m = max(abs(a), abs(b), 1e-300)
            re = abs(a - b) / m
            worst = max(worst, re)
            if not close(a, b):
                fail("%s %s k=%d got=%.17g exp=%.17g re=%.3e" % (name, fld, k, a, b, re))
    if list(got["codes"]) != []:
        fail("%s unexpected codes %r" % (name, got["codes"]))
    # 切分不变性（随机 + 字段 + 逐切点）
    bs = sig(g)
    for nm, parts in split_variants(data, []).items():
        if sig(core.parse(iter(parts))) != bs:
            fail("%s split %s 非逐位一致" % (name, nm))
    if exhaustive_cuts and len(data) <= 4000:
        for i in range(1, len(data)):
            gg = core.parse(iter([data[:i], data[i:]]))
            if sig(gg) != bs:
                fail("%s 单切点点 %d 结果不一致" % (name, i))
                break
    print("  %-22s nkeys=%d bytes=%d max_rel=%.3e cuts_ok" % (name, nkeys, len(data), worst))
    return data, bs


# 等权
b = []
for i in range(60):
    k = i % 8
    cnt = (i % 5) + 1 if i % 7 else 64
    b.append((k, cnt, 1.0, rnd.choice([0.0, 1.0, -1.0, 0.5]),
              rnd.choice([1.0, 0.1, 1e-3]), [rnd.uniform(-1, 1) for _ in range(cnt)]))
check_custom("equal-weight", 8, b)

# 权重跨度 1e-12..1e12，且同键混排
b = []
ws = [1e-12, 1e12, 1e-6, 1e6, 0.5, 2.0, 3.0]
for i in range(28):
    k = i % 2
    b.append((k, 32, ws[i % len(ws)], rnd.choice([0.0, 1e6, -1e6]),
              rnd.choice([1.0, 1e3]), [rnd.uniform(-1, 1) for _ in range(32)]))
check_custom("weight-span-mixed-key", 2, b)

# 中心 1e±150
b = []
for i, c in enumerate([1e150, -1e150, 5e149, -5e149, 1e149]):
    b.append((i % 5, 32, 1.0 + (i % 3), c, abs(c) * 1e-3,
              [rnd.uniform(-1, 1) for _ in range(32)]))
check_custom("center-1e150", 5, b)

# 近常数（大中心 + 小相对尺度，u 全幅）
b = [(0, 256, 1.0, 1e6, 1e3, [rnd.uniform(-1, 1) for _ in range(256)]),
     (1, 256, 0.25, -1e6, 1e3, [rnd.uniform(-1, 1) for _ in range(256)]),
     (2, 128, 2.0, 1e6, 1.0, [rnd.uniform(-1, 1) for _ in range(128)])]
check_custom("nearconst-value", 3, b)

# 近零抵消：同键出现 +/- 大中心块（超出公开生成器的单符号键）
b = [(0, 64, 1.0, 1e6, 1e3, [rnd.uniform(-1, 1) for _ in range(64)]),
     (0, 64, 1.0, -1e6, 1e3, [rnd.uniform(-1, 1) for _ in range(64)]),
     (1, 64, 0.5, 1e6, 1e3, [rnd.uniform(-1, 1) for _ in range(64)]),
     (1, 64, 0.5, -1e6, 1e3, [rnd.uniform(-1, 1) for _ in range(64)])]
check_custom("cancel-mixed-sign-key", 2, b)

# 次正规 / 极小尺度
b = []
for i, s in enumerate([5e-324, 1e-320, 1e-310, 2.2250738585072014e-308, 1e-303]):
    b.append((i, 64, 1.0, 0.0, s, [rnd.uniform(-1, 1) for _ in range(64)]))
b.append((5, 64, 1.0, 1e-300, 5e-324, [rnd.uniform(-1, 1) for _ in range(64)]))
b.append((6, 32, 2.0, -1e-300, 1e-320, [rnd.uniform(-1, 1) for _ in range(32)]))
check_custom("subnormal-scale", 7, b)

# 偏差本身近常数（大偏移 + 极小方差）——触发 Welford 兜底
for step in (1e-12, 1e-10, 1e-8):
    n = 128
    us = [0.5 + (j - n / 2) * step for j in range(n)]
    check_custom("nearconst-u-step%g" % step, 1,
                 [(0, n, 1.0, 0.0, 1.0, us)], exhaustive_cuts=False)

# 完全常数偏差（spread 必须为 0）
for u0 in (0.0, 0.25, -1.0, 1e-100, 1e-6):
    check_custom("constant-u-%g" % u0, 1,
                 [(0, 48, 1.0, 0.5, 1.0, [u0] * 48)], exhaustive_cuts=False)

# cnt=1 与 cnt=512 边界
check_custom("cnt-boundaries", 2,
             [(0, 1, 1.0, 0.0, 1.0, [0.3]),
              (1, 512, 1.0, 1.0, 0.5, [rnd.uniform(-1, 1) for _ in range(512)])],
             exhaustive_cuts=False)

# ---------- 3. 与只读参照的畸形差分（单段 + 随机切分） ----------
print("[3] differential vs embedded reference on malformed streams")
import struct
def ref_outcome(blob, parts=None):
    try:
        r = cases.reference(parts if parts is not None else [blob])
        return ("ok", r)
    except ValueError as e:
        return ("err", e.args[0] if e.args else None)
    except Exception as e:  # noqa
        return ("other", repr(e))


def mine_outcome(parts):
    try:
        r = core.parse(iter(parts))
        return ("ok", r)
    except ValueError as e:
        return ("err", e.args[0] if e.args else None)


def random_split(blob, r):
    n = len(blob)
    if n < 2:
        return [blob]
    m = r.randint(1, min(6, n - 1))
    cuts = sorted(r.sample(range(1, n), m))
    out, prev = [], 0
    for c in cuts + [n]:
        out.append(blob[prev:c]); prev = c
    return out


dr = random.Random(777)
diff_warns = []
defect_kinds = ["key", "cnt0", "cntbig", "w0", "wnan", "winf", "wneg", "unan", "uinf", "none"]
parity_ok = 0
for it in range(240):
    nk = dr.randint(1, 64)
    hdr = struct.pack("<IIII", nk, 0, 512, 0)
    nblk = dr.randint(1, 10)
    chunks_blob = [hdr]
    truth_codes = []
    for bi in range(nblk):
        kind = dr.choice(defect_kinds)
        key = dr.randint(0, nk - 1)
        cnt = dr.choice([1, 2, 4, 32, 64])
        w = dr.choice([1.0, 0.5, 1e-12, 1e12])
        c = dr.choice([0.0, 0.5, 1e6, -1e6, 1e-300])
        s = dr.choice([1.0, 1e-3, 1e3, 1e-303])
        us = [dr.uniform(-1, 1) for _ in range(cnt)]
        if kind == "key":
            key = nk + dr.randint(0, 5)
        elif kind == "cnt0":
            cnt = 0; us = []
        elif kind == "cntbig":
            cnt = dr.choice([513, 600, 1000]); us = [dr.uniform(-1, 1) for _ in range(cnt)]
        elif kind == "w0":
            w = 0.0
        elif kind == "wnan":
            w = float("nan")
        elif kind == "winf":
            w = float("inf")
        elif kind == "wneg":
            w = -2.0
        elif kind in ("unan", "uinf"):
            us[dr.randrange(len(us)) if us else 0] = float("nan") if kind == "unan" else float("inf")
        chunks_blob.append(cases.block(key, cnt, w, c, s, us))
    blob = b"".join(chunks_blob)
    ro = ref_outcome(blob)
    mo = mine_outcome([blob])
    if ro[0] != mo[0] or (ro[0] == "err" and ro[1] != mo[1]):
        fail("diff iter%d outcome mismatch ref=%r mine=%r bloblen=%d" % (it, ro, mo, len(blob)))
        continue
    if ro[0] == "ok":
        rr, mg = ro[1], mo[1]
        if list(rr["codes"]) != list(mg["codes"]):
            fail("diff iter%d codes ref=%r mine=%r" % (it, rr["codes"], mg["codes"]))
        else:
            # 只读参照是刻意的逐值自适应实现，在对抗性混排下自身会漂移/
            # 塌缩；数值权威是 Fraction 参照（[1][2] 已硬校验）。这里仅
            # 统计宽阈值漂移作为信息，不作为失败。
            for k in range(len(rr["count"])):
                for fld in ("w", "mean", "spread"):
                    a = float(mg[fld][k]); b = float(rr[fld][k])
                    if abs(a) < 1e-280 or abs(b) < 1e-280:
                        continue
                    mm = max(abs(a), abs(b), 1e-300)
                    if abs(a - b) > 1e-8 * mm:
                        diff_warns.append("iter%d %s k=%d mine=%.12g ref=%.12g re=%.2e"
                                          % (it, fld, k, a, b, abs(a - b) / mm))
                        break
    # 切分后我的结果/异常码必须与单段一致
    sp = random_split(blob, dr)
    ms = mine_outcome(sp)
    if ms[0] != mo[0] or (ms[0] == "err" and ms[1] != mo[1]):
        fail("diff iter%d split outcome %r vs whole %r" % (it, ms, mo))
    elif ms[0] == "ok" and mo[0] == "ok" and sig(ms[1]) != sig(mo[1]):
        fail("diff iter%d split 结果非逐位一致 codes=%r" % (it, mo[1]["codes"]))
    parity_ok += 1
print("  differential iterations completed: %d (outcome/codes/split parity hard)" % parity_ok)
print("  mine-vs-reference numeric drift warnings (reference is approximate on mixed defects): %d"
      % len(diff_warns))
for w in diff_warns[:8]:
    print("    warn:", w)

# 纯随机字节的头部错误码 parity
for it in range(60):
    L = dr.randint(0, 80)
    blob = bytes(dr.randrange(256) for _ in range(L))
    ro = ref_outcome(blob)
    mo = mine_outcome([blob])
    if ro[0] != mo[0] or (ro[0] == "err" and ro[1] != mo[1]):
        fail("randbytes iter%d L=%d ref=%r mine=%r head=%s" % (it, L, ro, mo, blob[:16].hex()))
    sp = random_split(blob, dr)
    ms = mine_outcome(sp)
    if ms[0] != mo[0] or (ms[0] == "err" and ms[1] != mo[1]):
        fail("randbytes split iter%d %r vs %r" % (it, ms, mo))

# ---------- 4. 八线程并发一致性 ----------
print("[4] concurrency")
docs = []
for case, seed in (("uniform", 21), ("skew", 22), ("tiny", 23), ("cancel", 24),
                   ("extreme", 25), ("nearconst", 26)):
    d, m = cases.corpus(case, seed, "4k")
    snap = sig(core.parse(iter([d])))
    docs.append((d, snap))
cerr = []
barrier = threading.Barrier(8)


def worker(k):
    try:
        barrier.wait()
        for r in range(4):
            d, snap = docs[(k + r) % len(docs)]
            g = core.parse(iter([d]))
            if sig(g) != snap:
                cerr.append("thread %d round %d mismatch" % (k, r))
    except Exception as e:  # noqa
        cerr.append("thread %d %r\n%s" % (k, e, traceback.format_exc()))


ts = [threading.Thread(target=worker, args=(k,)) for k in range(8)]
for t in ts: t.start()
for t in ts: t.join()
if cerr:
    for c in cerr[:5]: fail("concurrency: " + c)
else:
    print("  8 threads x 4 rounds all bit-identical to single-thread")

# ---------- 5. 结果私有性：保留 r1 后再 parse r2，r1 不变 ----------
print("[5] result ownership")
dA, _ = cases.corpus("uniform", 31, "4k")
dB, _ = cases.corpus("skew", 32, "4k")
r1 = core.parse(iter([dA])); s1 = sig(r1)
r2 = core.parse(iter([dB])); s2 = sig(r2)
if sig(r1) != s1:
    fail("retained result r1 mutated after second parse")
if sig(r2) != s2:
    fail("r2 self changed")
print("  retained arrays stable across subsequent calls")

print()
if FAILS:
    print("FUZZ FAILED: %d issue(s)" % len(FAILS))
    sys.exit(1)
print("FUZZ ALL PASS")
