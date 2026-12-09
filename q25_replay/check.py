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
SMALL = ("train", "skew", "mixedver", "single", "badseq", "extreme", "cancel",
         "subnormal", "nearconst")
PATHO = ("extreme", "cancel", "subnormal", "nearconst")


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


def expect_exact(meta):
    """高精度独立参照：以有理数精确递推，不经过浮点累加。"""
    K = meta["K"]
    base = Fraction(meta["base"])
    mom = [Fraction(0)] * K
    acc = [Fraction(0)] * K
    total = Fraction(0)
    nfr = 0
    prev = 0
    for ver, cnt, scale, seq, vals in meta["frames"]:
        if ver != prev:
            mom = [Fraction(0)] * K
            prev = ver
        fs = Fraction(0)
        for v in vals:
            fs += Fraction(v)
        g = fs * Fraction(scale) * base
        j = nfr % K
        m = mom[j] / 2 + g
        mom[j] = m
        acc[j] = acc[j] + m / 4
        total += g
        nfr += 1
    return {"params": [float(x) for x in acc], "mom": [float(x) for x in mom],
            "values": meta["values"], "frames": nfr, "total": float(total),
            "codes": list(meta["codes"])}


def verify(got, exp, tag):
    if not isinstance(got, dict):
        fail("%s 返回值不是字典" % tag)
    for k in ("params", "mom", "values", "frames", "total", "codes"):
        if k not in got:
            fail("%s 返回值缺少 %s" % (tag, k))
    if int(got["frames"]) != exp["frames"]:
        fail("%s 帧数 %r 期望 %d" % (tag, got["frames"], exp["frames"]))
    if int(got["values"]) != exp["values"]:
        fail("%s 数值数 %r 期望 %d" % (tag, got["values"], exp["values"]))
    if list(got["codes"]) != list(exp["codes"]):
        fail("%s 错误码 %r 期望 %r" % (tag, list(got["codes"]), exp["codes"]))
    gp = list(got["params"])
    gm = list(got["mom"])
    if len(gp) != len(exp["params"]) or len(gm) != len(exp["mom"]):
        fail("%s 分量个数 %d/%d 期望 %d/%d"
             % (tag, len(gp), len(gm), len(exp["params"]), len(exp["mom"])))
    for j, (a, b) in enumerate(zip(gp, exp["params"])):
        if not close(a, b):
            fail("%s 参数 %d = %r 期望 %r" % (tag, j, a, b))
    for j, (a, b) in enumerate(zip(gm, exp["mom"])):
        if not close(a, b):
            fail("%s 动量 %d = %r 期望 %r" % (tag, j, a, b))
    if not close(got["total"], exp["total"]):
        fail("%s 总量 %r 期望 %r" % (tag, got["total"], exp["total"]))


def run(parts):
    return core.replay(iter(parts))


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
    """小规模与大十倍的规模各自的每数值成本之比（越大越平坦）。"""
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
    # 一、切分矩阵：整块 / 逐字节 / 二分 / 随机 / 字段边界，九类语料逐一比对
    for case in SMALL:
        data, meta, exp = expect_of(case, 7, "4k")
        starts = meta["starts"]
        verify(run([data]), exp, case + "/whole")
        cross([data], exp, case + "/whole")
        if data:
            verify(run([data[i:i + 1] for i in range(len(data))]), exp, case + "/byte")
            verify(run(cases.split(data, "half", starts=starts)), exp, case + "/half")
            verify(run(cases.split(data, "fields", starts=starts)), exp, case + "/fields")
        for s in (1, 2, 3, 5):
            verify(run(cases.split(data, "random", seed=s, k=7, starts=starts)),
                   exp, case + "/random%d" % s)

    # 二、空输入与空片段
    empty = cases.corpus("empty", 3, "4k")[0]
    verify(run([empty]), {"params": [0.0] * 8, "mom": [0.0] * 8, "frames": 0,
                          "values": 0, "total": 0.0, "codes": []}, "empty")
    data, meta, exp = expect_of("train", 8, "4k")
    parts = []
    for i in range(0, len(data), 37):
        parts.extend([b"", data[i:i + 37], b""])
    verify(run(parts), exp, "空片段")

    # 三、版本矩阵：三版本混排、同一实例连续处理、切换处复位
    data, meta, exp = expect_of("mixedver", 9, "1m")
    verify(run(cases.split(data, "half", starts=meta["starts"])), exp, "mixedver/half")
    cross([data], exp, "mixedver/ref")
    vers = sorted({f[0] for f in meta["frames"]})
    if vers != [1, 2, 3]:
        fail("混排语料未覆盖三种版本: %r" % (vers,))

    # 四、规模矩阵 400 KB / 1 MB / 4 MB：吞吐、峰值内存、缓冲复用
    for size in ("400k", "1m", "4m"):
        data, meta, exp = expect_of("train", 10, size)
        core.reset_stats()
        verify(run([data]), exp, "scale/" + size)
        if core.stats().get("alloc", 0) > 1:
            fail("%s 档工作缓冲被分配 %d 次" % (size, core.stats()["alloc"]))
        pk = peak_of(lambda: run([data]))
        if pk > PEAK_MAX:
            fail("%s 档单次调用峰值分配 %d 字节超过 %d" % (size, pk, PEAK_MAX))
    small, smeta, _e = expect_of("train", 10, "400k")
    big, bmeta, _e = expect_of("train", 10, "4m")
    nsm = max(1, int(bmeta["values"] / smeta["values"]))
    flat = 0.0
    for _ in range(3):
        flat = max(flat, scale_ratio(small, nsm, big, smeta["values"], bmeta["values"]))
    if flat < 0.9:
        fail("规模放大 10 倍每单位成本变差 %.1f%% 超过 10%%" % (100.0 * (1.0 - flat)))

    # 五、吞吐：与只读参照在同一份 4 MB 语料上比
    data, meta, exp = expect_of("train", 13, "4m")
    tb = best_time(lambda: cases.reference([data]), 2)
    tn = best_time(lambda: run([data]), 3)
    ratio = tb / max(tn, 1e-9)
    if ratio < MIN_RATIO:
        fail("吞吐比 %.2f 未到 %.0f 倍（参照 %.1f ms，当前 %.1f ms）"
             % (ratio, MIN_RATIO, tb * 1e3, tn * 1e3))

    # 六、畸形矩阵：六类错误逐类精确匹配，坏帧之后流继续
    hdr = cases.corpus("empty", 3, "4k")[0]
    good1 = cases.frame(1, 3, 1.0, 1, [1.0, 2.0, 3.0])
    good2 = cases.frame(1, 2, 1.0, 2, [4.0, 5.0])
    for code, bad in (
        (43001, cases.frame(9, 2, 1.0, 1, [7.0, 8.0])),
        (43002, cases.frame(1, 0, 1.0, 2, [])),
        (43003, cases.frame(1, 2, 0.0, 2, [7.0, 8.0])),
        (43006, cases.frame(1, 2, 1.0, 9, [7.0, 8.0])),
    ):
        got = run([hdr + good1 + bad + good2])
        if list(got["codes"]) != [code]:
            fail("畸形码 %d 得到 %r" % (code, list(got["codes"])))
        if got["frames"] != 2 or got["values"] != 5:
            fail("畸形码 %d 之后流未继续：帧 %r 数值 %r"
                 % (code, got["frames"], got["values"]))
        if not close(got["total"], 6.0 + 9.0):
            fail("畸形码 %d 之后总量 %r 不对" % (code, got["total"]))
    for code, blob in (
        (43004, b"\x00" * 4 + hdr[4:]),
        (43005, hdr[:9]),
        (43003, hdr[:8] + b"\x00" * 8),
    ):
        try:
            run([blob])
            fail("致命码 %d 未抛出" % code)
        except ValueError as e:
            if not e.args or e.args[0] != code:
                fail("致命码 %r 期望 %d" % (e.args[:1], code))
    trunc = hdr + good1 + cases.frame(1, 3, 1.0, 2, [1.0, 2.0, 3.0])[:-5]
    got = run([trunc])
    if got["frames"] != 1 or got["codes"]:
        fail("尾部残帧应丢弃：帧 %r 码 %r" % (got["frames"], got["codes"]))

    # 七、数值矩阵：极大极小混排 / 近零抵消 / 次正规数 / 近常数，误差不超 1e-12
    for case in PATHO:
        data, meta, exp = expect_of(case, 17, "4k")
        verify(run(cases.split(data, "byte", starts=meta["starts"])), exp, case + "/byte")
        cross([data], exp, case + "/ref")

    # 八、稳定性：连续 200 轮不退化、不泄漏
    data, meta, exp = expect_of("train", 19, "4k")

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

    # 九、并发：8 线程结果与单线程逐项一致
    docs = []
    for case, seed in (("train", 21), ("mixedver", 22), ("extreme", 23), ("badseq", 24)):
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

    # 十、工具链
    bench.main()
    print("OK replay")
    sys.exit(0)


if __name__ == "__main__":
    main()



