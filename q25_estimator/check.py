"""公开检查：只验契约、错误码、资源与吞吐（期望值由高精度有理数参照给出）。"""
import gc
import sys
import threading
import time
import tracemalloc
from decimal import Decimal, getcontext
from fractions import Fraction

import bench
import cases
import core

REL = 1e-12
PEAK_MAX = 4096
MIN_RATIO = 20.0
KEYS = 64
CASES = ("uniform", "skew", "single", "extreme", "cancel", "nearconst", "tiny")
PATHO = ("extreme", "cancel", "nearconst", "tiny")
getcontext().prec = 60


def fail(msg):
    print("FAIL %s" % msg)
    sys.exit(1)


def close(a, b):
    a = float(a)
    b = float(b)
    if a != a and b != b:
        return True
    m = max(abs(a), abs(b), 1e-300)
    return abs(a - b) <= REL * m


def _sqrt(frac):
    if frac <= 0:
        return 0.0
    d = Decimal(frac.numerator) / Decimal(frac.denominator)
    return float(d.sqrt())


def expect_exact(meta):
    """高精度独立参照：取值为精确有理数，按定义精确求均值与离散度。"""
    keys = KEYS
    W = [Fraction(0)] * keys
    S = [Fraction(0)] * keys
    N = [0] * keys
    vals = [[] for _ in range(keys)]
    for key, cnt, w, c, s, us in meta["blocks"]:
        fw = Fraction(w)
        fc = Fraction(c)
        fs = Fraction(s)
        W[key] += fw * cnt
        for u in us:
            y = fc + fs * Fraction(u)
            vals[key].append((fw, y))
            S[key] += fw * y
        N[key] += cnt
    mean = [0.0] * keys
    spread = [0.0] * keys
    for k in range(keys):
        if N[k] == 0 or W[k] == 0:
            continue
        mu = S[k] / W[k]
        mean[k] = float(mu)
        m2 = Fraction(0)
        for fw, y in vals[k]:
            d = y - mu
            m2 += fw * d * d
        spread[k] = _sqrt(m2 / W[k])
    return {"count": N, "w": [float(x) for x in W], "mean": mean,
            "spread": spread, "codes": list(meta["codes"])}


def verify(got, exp, tag):
    if not isinstance(got, dict):
        fail("%s 返回值不是字典" % tag)
    for k in ("count", "w", "mean", "spread", "codes"):
        if k not in got:
            fail("%s 返回值缺少 %s" % (tag, k))
    cnt = [int(x) for x in got["count"]]
    if len(cnt) != len(exp["count"]):
        fail("%s 键个数 %d 期望 %d" % (tag, len(cnt), len(exp["count"])))
    for k in range(len(cnt)):
        if cnt[k] != exp["count"][k]:
            fail("%s 键 %d 条数 %r 期望 %d" % (tag, k, cnt[k], exp["count"][k]))
        for name in ("w", "mean", "spread"):
            gv = list(got[name])
            if len(gv) != len(exp[name]):
                fail("%s %s 长度 %d 期望 %d" % (tag, name, len(gv), len(exp[name])))
            if not close(gv[k], exp[name][k]):
                fail("%s 键 %d %s=%r 期望 %r" % (tag, k, name, gv[k], exp[name][k]))
    if list(got["codes"]) != list(exp["codes"]):
        fail("%s 错误码 %r 期望 %r" % (tag, list(got["codes"]), exp["codes"]))


def run(parts):
    return core.parse(iter(parts))


def cross(parts, exp, tag):
    verify(cases.reference(parts), exp, tag + "/参照")


def expect_of(case, seed, size):
    data, meta = cases.corpus(case, seed, size)
    return data, meta, expect_exact(meta)


def best_time(fn, rounds=3):
    best = None
    for _ in range(rounds):
        t0 = time.perf_counter()
        fn()
        dt = time.perf_counter() - t0
        if best is None or dt < best:
            best = dt
    return best


def peak_of(fn):
    tracemalloc.start()
    tracemalloc.reset_peak()
    fn()
    _cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return peak


def scale_ratio(small, nsm, big, nsv, nbv, rounds=7):
    cs = cb = 1e18
    for _ in range(rounds):
        t0 = time.perf_counter()
        for _ in range(nsm):
            run([small])
        dt = time.perf_counter() - t0
        cs = min(cs, dt / (nsm * nsv))
        t0 = time.perf_counter()
        run([big])
        dt = time.perf_counter() - t0
        cb = min(cb, dt / nbv)
    return cs / cb


def main():
    # 一、切分矩阵：整块 / 逐字节 / 二分 / 随机 / 字段边界
    for case in CASES:
        data, meta, exp = expect_of(case, 7, "4k")
        starts = meta["starts"]
        verify(run([data]), exp, case + "/whole")
        cross([data], exp, case + "/whole")
        if data:
            verify(run(cases.split(data, "half", starts=starts)), exp, case + "/half")
            verify(run(cases.split(data, "fields", starts=starts)), exp, case + "/fields")
        for s in (1, 2, 3, 5):
            verify(run(cases.split(data, "random", seed=s, k=9, starts=starts)),
                   exp, case + "/random%d" % s)
    data, meta, exp = expect_of("uniform", 7, "4k")
    verify(run([data[i:i + 1] for i in range(len(data))]), exp, "uniform/byte")

    # 二、空输入与空片段
    head = cases.corpus("empty", 3, "4k")[0]
    empty = {"count": [0] * KEYS, "w": [0.0] * KEYS, "mean": [0.0] * KEYS,
             "spread": [0.0] * KEYS, "codes": []}
    verify(run([head]), empty, "empty")
    data, meta, exp = expect_of("uniform", 8, "4k")
    parts = []
    for i in range(0, len(data), 29):
        parts.extend([b"", data[i:i + 29], b""])
    verify(run(parts), exp, "空片段")

    # 三、规模矩阵 400 KB / 1 MB / 4 MB：峰值内存与缓冲复用
    for size in ("400k", "1m", "4m"):
        data, meta, exp = expect_of("skew", 10, size)
        core.reset_stats()
        verify(run([data]), exp, "scale/" + size)
        if core.stats().get("alloc", 0) > 1:
            fail("%s 档工作缓冲被分配 %d 次" % (size, core.stats()["alloc"]))
        pk = peak_of(lambda: run([data]))
        if pk > PEAK_MAX:
            fail("%s 档单次调用峰值分配 %d 字节超过 %d" % (size, pk, PEAK_MAX))
    small, smeta, _e = expect_of("skew", 10, "400k")
    big, bmeta, _e = expect_of("skew", 10, "4m")
    nsm = max(1, int(len(big) / len(small)))
    flat = 0.0
    for _ in range(3):
        flat = max(flat, scale_ratio(small, nsm, big, len(small), len(big)))
    if flat < 0.9:
        fail("规模放大 10 倍每字节成本变差 %.1f%% 超过 10%%" % (100.0 * (1.0 - flat)))

    # 四、吞吐：与只读参照在同一份 4 MB 语料上比
    data, meta, exp = expect_of("skew", 13, "1m")
    tb = best_time(lambda: cases.reference([data]), 1)
    tn = best_time(lambda: run([data]), 3)
    ratio = tb / max(tn, 1e-9)
    if ratio < MIN_RATIO:
        fail("吞吐比 %.2f 未到 %.0f 倍（参照 %.1f ms，当前 %.1f ms）"
             % (ratio, MIN_RATIO, tb * 1e3, tn * 1e3))

    # 五、畸形矩阵：六类错误逐类精确匹配，坏块之后流继续
    def blk(key, cnt, w, c, s, us):
        return cases.block(key, cnt, w, c, s, us)

    good = blk(1, 32, 1.0, 0.5, 1.0, [0.25] * 32)
    for code, bad in (
        (45001, blk(KEYS, 32, 1.0, 0.5, 1.0, [0.25] * 32)),
        (45002, blk(2, 0, 1.0, 0.5, 1.0, [])),
        (45003, blk(2, 32, 0.0, 0.5, 1.0, [0.25] * 32)),
    ):
        got = run([head + good + bad + good])
        if list(got["codes"]) != [code]:
            fail("畸形码 %d 得到 %r" % (code, list(got["codes"])))
        if got["count"][1] != 64:
            fail("畸形码 %d 之后流未继续：键 1 条数 %r" % (code, got["count"][1]))
    for code, blob in (
        (45004, head + blk(3, 4, 1.0, 0.5, 1.0, [0.5, float("nan"), 0.5, 0.5])),
        (45005, b"\x00" * 4 + cases.corpus("empty", 3, "4k")[0][4:]),
        (45006, head[:9]),
    ):
        try:
            run([blob])
            fail("致命码 %d 未抛出" % code)
        except ValueError as e:
            if not e.args or e.args[0] != code:
                fail("致命码 %r 期望 %d" % (e.args[:1], code))

    # 六、数值矩阵：极大极小混排 / 近零抵消 / 近常数 / 次正规尺度
    for case in PATHO:
        data, meta, exp = expect_of(case, 17, "4k")
        verify(run(cases.split(data, "byte", starts=meta["starts"])), exp, case + "/byte")
        cross([data], exp, case + "/ref")

    # 七、稳定性：连续 200 轮不退化、不泄漏
    data, meta, exp = expect_of("uniform", 19, "4k")

    def burst(rounds=7, n=200):
        best = 1e18
        for _ in range(rounds):
            t0 = time.thread_time()
            for _ in range(n):
                run([data])
            dt = time.thread_time() - t0
            best = min(best, dt)
        return best

    t_first = burst()
    for _ in range(200):
        run([data])
    t_last = burst()
    if t_last > 1.35 * t_first:
        for _ in range(200):
            run([data])
        t_last = min(t_last, burst())
    if t_last > 1.35 * t_first:
        fail("连续调用后耗时增长 %.1f%%" % (100.0 * (t_last / t_first - 1.0)))
    tracemalloc.start()
    for _ in range(20):
        run([data])
    gc.collect()
    cur1 = tracemalloc.get_traced_memory()[0]
    for _ in range(200):
        run([data])
    gc.collect()
    cur2 = tracemalloc.get_traced_memory()[0]
    tracemalloc.stop()
    if cur2 - cur1 > 4096:
        fail("连续调用后常驻分配增长 %d 字节" % (cur2 - cur1))

    # 八、并发：8 线程结果与单线程逐项一致
    docs = []
    for case, seed in (("uniform", 21), ("skew", 22), ("tiny", 23), ("cancel", 24)):
        data, meta, exp = expect_of(case, seed, "4k")
        docs.append((data, exp))
    errors = []
    barrier = threading.Barrier(8)

    def work(k):
        try:
            barrier.wait()
            for r in range(2):
                data, exp = docs[(k + r) % len(docs)]
                verify(run([data]), exp, "并发%d" % k)
        except SystemExit:
            errors.append("线程 %d 断言失败" % k)
        except Exception as e:  # noqa: BLE001
            errors.append("线程 %d 抛 %r" % (k, e))

    threads = [threading.Thread(target=work, args=(k,)) for k in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        fail("并发不一致: " + errors[0])

    # 九、工具链
    bench.main()
    print("OK estimator")
    sys.exit(0)


if __name__ == "__main__":
    main()
