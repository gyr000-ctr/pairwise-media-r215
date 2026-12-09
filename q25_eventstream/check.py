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
SMALL = ("fixed", "var", "wide", "mixed", "single", "vermix", "badseq",
         "extreme", "cancel", "subnormal")
PATHO = ("extreme", "cancel", "subnormal")
LENS = {1: 1, 2: 2, 3: 4}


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
    xor = 0
    kinds = [0, 0, 0, 0]
    nbytes = 0
    maxlen = 0
    acc = Fraction(0)
    for ver, kind, seq, plen, val in meta["records"]:
        acc += Fraction(val)
        xor ^= ((seq & 0xFFFF) << 8) | kind
        kinds[kind - 1] += 1
        nbytes += 5 + LENS[ver] + plen
        if plen > maxlen:
            maxlen = plen
    return {"events": len(meta["records"]), "bytes": nbytes, "xor": xor,
            "kinds": kinds, "maxlen": maxlen, "sum": float(acc),
            "codes": list(meta["codes"])}


def verify(got, exp, tag):
    if not isinstance(got, dict):
        fail("%s 返回值不是字典" % tag)
    for k in ("events", "bytes", "sum", "xor", "kinds", "maxlen", "codes"):
        if k not in got:
            fail("%s 返回值缺少 %s" % (tag, k))
    for k in ("events", "bytes", "xor", "maxlen"):
        if int(got[k]) != exp[k]:
            fail("%s %s=%r 期望 %r" % (tag, k, got[k], exp[k]))
    if [int(x) for x in got["kinds"]] != exp["kinds"]:
        fail("%s 种类计数 %r 期望 %r" % (tag, got["kinds"], exp["kinds"]))
    if list(got["codes"]) != list(exp["codes"]):
        fail("%s 错误码 %r 期望 %r" % (tag, list(got["codes"]), exp["codes"]))
    if not close(got["sum"], exp["sum"]):
        fail("%s 取值和 %r 期望 %r" % (tag, got["sum"], exp["sum"]))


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
    # 一、切分矩阵：整块 / 逐字节 / 二分 / 随机 / 字段边界，十类语料逐一比对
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
            verify(run(cases.split(data, "random", seed=s, k=9, starts=starts)),
                   exp, case + "/random%d" % s)

    # 二、空输入与空片段
    empty = cases.corpus("empty", 3, "4k")[0]
    verify(run([empty]), {"events": 0, "bytes": 0, "sum": 0.0, "xor": 0,
                          "kinds": [0, 0, 0, 0], "maxlen": 0, "codes": []}, "empty")
    data, meta, exp = expect_of("mixed", 8, "4k")
    parts = []
    for i in range(0, len(data), 23):
        parts.extend([b"", data[i:i + 23], b""])
    verify(run(parts), exp, "空片段")

    # 三、版本矩阵：三版本混排、同一实例连续处理、各版本序号独立
    data, meta, exp = expect_of("vermix", 9, "1m")
    verify(run(cases.split(data, "half", starts=meta["starts"])), exp, "vermix/half")
    cross([data], exp, "vermix/ref")
    vers = sorted({r[0] for r in meta["records"]})
    if vers != [1, 2, 3]:
        fail("混排语料未覆盖三种版本: %r" % (vers,))

    # 四、规模矩阵 400 KB / 1 MB / 4 MB：峰值内存、缓冲复用
    for size in ("400k", "1m", "4m"):
        data, meta, exp = expect_of("mixed", 10, size)
        core.reset_stats()
        verify(run([data]), exp, "scale/" + size)
        if core.stats().get("alloc", 0) > 1:
            fail("%s 档工作缓冲被分配 %d 次" % (size, core.stats()["alloc"]))
        pk = peak_of(lambda: run([data]))
        if pk > PEAK_MAX:
            fail("%s 档单次调用峰值分配 %d 字节超过 %d" % (size, pk, PEAK_MAX))
    small, smeta, _e = expect_of("mixed", 10, "400k")
    big, bmeta, _e = expect_of("mixed", 10, "4m")
    nsm = max(1, int(len(big) / len(small)))
    flat = 0.0
    for _ in range(3):
        flat = max(flat, scale_ratio(small, nsm, big, len(small), len(big)))
    if flat < 0.9:
        fail("规模放大 10 倍每字节成本变差 %.1f%% 超过 10%%" % (100.0 * (1.0 - flat)))

    # 五、吞吐：与只读参照在同一份 4 MB 语料上比
    data, meta, exp = expect_of("mixed", 13, "4m")
    tb = best_time(lambda: cases.reference([data]), 2)
    tn = best_time(lambda: run([data]), 3)
    ratio = tb / max(tn, 1e-9)
    if ratio < MIN_RATIO:
        fail("吞吐比 %.2f 未到 %.0f 倍（参照 %.1f ms，当前 %.1f ms）"
             % (ratio, MIN_RATIO, tb * 1e3, tn * 1e3))

    # 六、畸形矩阵：六类错误逐类精确匹配，坏帧之后流继续
    def rec(ver, kind, seq, payload, crc_delta=0):
        return cases.record(ver, kind, seq, payload, crc_delta)

    good1 = rec(1, 1, 1, (7).to_bytes(4, "little", signed=True))
    good2 = rec(1, 2, 2, b"\x00\x00\x00\x00\x00\x00\xf0\x3f")
    pl4 = (5).to_bytes(4, "little", signed=True)
    for code, bad in (
        (44001, rec(9, 1, 2, pl4)),
        (44005, rec(1, 7, 2, pl4)),
        (44002, rec(1, 1, 2, b"\x00\x00")),
        (44003, rec(3, 3, 2, b"\x00" * 5000)),
        (44006, rec(1, 1, 9, pl4)),
        (44004, rec(1, 1, 2, pl4, crc_delta=1)),
    ):
        got = run([good1 + bad + good2])
        if list(got["codes"]) != [code]:
            fail("畸形码 %d 得到 %r" % (code, list(got["codes"])))
        if got["events"] != 2:
            fail("畸形码 %d 之后流未继续：事件 %r" % (code, got["events"]))
        if not close(got["sum"], 8.0):
            fail("畸形码 %d 之后取值和 %r 不对" % (code, got["sum"]))
    trunc = good1 + rec(1, 1, 2, pl4)[:-2]
    got = run([trunc])
    if got["events"] != 1 or got["codes"]:
        fail("尾部残记录应丢弃：事件 %r 码 %r" % (got["events"], got["codes"]))

    # 七、数值矩阵：极大极小混排 / 近零抵消 / 次正规数，误差不超 1e-12
    for case in PATHO:
        data, meta, exp = expect_of(case, 17, "4k")
        verify(run(cases.split(data, "byte", starts=meta["starts"])), exp, case + "/byte")
        cross([data], exp, case + "/ref")

    # 八、稳定性：连续 200 轮不退化、不泄漏
    data, meta, exp = expect_of("mixed", 19, "4k")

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
    for case, seed in (("mixed", 21), ("vermix", 22), ("extreme", 23), ("badseq", 24)):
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
    print("OK eventstream")
    sys.exit(0)


if __name__ == "__main__":
    main()
