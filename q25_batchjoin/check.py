"""公开检查：只验契约、错误码、资源与吞吐（期望值由两条独立参照给出）。"""
import gc
import sys
import threading
import time
import tracemalloc
from fractions import Fraction

import bench
import cases
import core

REL = 1e-12
PEAK_MAX = 4096
MIN_RATIO = 20.0
LENS = {1: 1, 2: 2, 3: 4}
CASES = ("uniform", "skew", "single", "vermix", "badseq", "extreme", "cancel",
         "subnormal")
PATHO = ("extreme", "cancel", "subnormal")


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


def expect_from(meta):
    """由语料说明直接给出期望，不经过任何解析。"""
    base = Fraction(meta["base"])
    total = Fraction(0)
    weight = Fraction(0)
    nvals = 0
    for ver, cnt, w, seq, vals in meta["batches"]:
        fw = Fraction(w)
        s = Fraction(0)
        for v in vals:
            s += Fraction(v)
        total += fw * s * base
        weight += fw * cnt
        nvals += cnt
    wt = float(weight)
    tt = float(total)
    return {"batches": len(meta["batches"]), "values": nvals, "weight": wt,
            "total": tt, "ratio": tt / wt if wt > 0.0 else 0.0,
            "codes": list(meta["codes"])}


def verify(got, exp, tag):
    if not isinstance(got, dict):
        fail("%s 返回值不是字典" % tag)
    for k in ("batches", "values", "weight", "total", "ratio", "codes"):
        if k not in got:
            fail("%s 返回值缺少 %s" % (tag, k))
    for k in ("batches", "values"):
        if int(got[k]) != exp[k]:
            fail("%s %s=%r 期望 %r" % (tag, k, got[k], exp[k]))
    for k in ("weight", "total", "ratio"):
        if not close(got[k], exp[k]):
            fail("%s %s=%r 期望 %r" % (tag, k, got[k], exp[k]))
    if list(got["codes"]) != list(exp["codes"]):
        fail("%s 错误码 %r 期望 %r" % (tag, list(got["codes"]), exp["codes"]))


def run(parts):
    return core.parse(iter(parts))


def cross(parts, exp, tag):
    verify(cases.reference(parts), exp, tag + "/参照")


def expect_of(case, seed, size):
    data, meta = cases.corpus(case, seed, size)
    return data, meta, expect_from(meta)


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
            verify(run([data[i:i + 1] for i in range(len(data))]), exp, case + "/byte")
            verify(run(cases.split(data, "half", starts=starts)), exp, case + "/half")
            verify(run(cases.split(data, "fields", starts=starts)), exp, case + "/fields")
        for s in (1, 2, 3, 5):
            verify(run(cases.split(data, "random", seed=s, k=9, starts=starts)),
                   exp, case + "/random%d" % s)

    # 二、合并与到达顺序无关：同一批集合换三种顺序，结果必须一致
    base_data, meta = cases.corpus("skew", 11, "1m")
    bl = [(b[0], b[2], list(b[4])) for b in meta["batches"]]
    ref = None
    for k in (0, 1, 2):
        order = bl if k == 0 else (bl[::-1] if k == 1 else bl[1::2] + bl[0::2])
        data, meta2 = cases.pack(order)
        got = run([data])
        exp2 = expect_from(meta2)
        verify(got, exp2, "perm%d" % k)
        if ref is None:
            ref = got
        else:
            for key in ("weight", "total", "ratio"):
                if not close(got[key], ref[key]):
                    fail("换序后 %s=%r 与 %r 不一致" % (key, got[key], ref[key]))
    data, meta, exp = expect_of("skew", 8, "4k")
    parts = []
    for i in range(0, len(data), 37):
        parts.extend([b"", data[i:i + 37], b""])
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
    data, meta, exp = expect_of("skew", 13, "4m")
    tb = best_time(lambda: cases.reference([data]), 1)
    tn = best_time(lambda: run([data]), 3)
    ratio = tb / max(tn, 1e-9)
    if ratio < MIN_RATIO:
        fail("吞吐比 %.2f 未到 %.0f 倍（参照 %.1f ms，当前 %.1f ms）"
             % (ratio, MIN_RATIO, tb * 1e3, tn * 1e3))

    # 五、畸形矩阵：六类错误逐类精确匹配，坏批之后流继续
    def bt(ver, w, vals, seq=1):
        return cases.batch(ver, len(vals), w, seq, vals)

    head = cases.pack([])[0]
    good = bt(1, 1.0, [1.0] * 8)
    for code, bad in (
        (46001, bt(9, 1.0, [1.0] * 8)),
        (46002, bt(1, 1.0, [])),
        (46003, bt(1, 0.0, [1.0] * 8)),
        (46006, bt(1, 1.0, [1.0] * 8, seq=9)),
    ):
        got = run([head + good + bad + bt(1, 1.0, [2.0] * 8, seq=2)])
        if list(got["codes"]) != [code]:
            fail("畸形码 %d 得到 %r" % (code, list(got["codes"])))
        if got["batches"] != 2 or got["values"] != 16:
            fail("畸形码 %d 之后流未继续：批 %r 值 %r"
                 % (code, got["batches"], got["values"]))
        if not close(got["total"], 8.0 + 16.0):
            fail("畸形码 %d 之后总量 %r 不对" % (code, got["total"]))
    got = run([head + bt(1, 1.0, [float("nan")] + [1.0] * 7)])
    if list(got["codes"]) != [46004]:
        fail("非有限值批应报 46004，得到 %r" % (list(got["codes"]),))
    for code, blob in (
        (46005, head[:9]),
        (46005, head[:8] + b"\x00" * 8),
    ):
        try:
            run([blob])
            fail("致命码 %d 未抛出" % code)
        except ValueError as e:
            if not e.args or e.args[0] != code:
                fail("致命码 %r 期望 %d" % (e.args[:1], code))
    trunc = head + good + bt(1, 1.0, [1.0] * 8, seq=2)[:-3]
    got = run([trunc])
    if got["batches"] != 1 or got["codes"]:
        fail("尾部残批应丢弃：批 %r 码 %r" % (got["batches"], got["codes"]))

    # 六、数值矩阵：极大极小混排 / 近零抵消 / 次正规数 / 权重悬殊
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
    for case, seed in (("uniform", 21), ("skew", 22), ("vermix", 23), ("badseq", 24)):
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
    print("OK batchjoin")
    sys.exit(0)


if __name__ == "__main__":
    main()
