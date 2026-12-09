import sys, time, tracemalloc
sys.path.insert(0, "/home/gyr/feedback/uid77090/q25_estimator")
import cases, core, check


def best_time(fn, rounds=3):
    best = None
    for _ in range(rounds):
        t0 = time.perf_counter()
        fn()
        dt = time.perf_counter() - t0
        best = dt if best is None or dt < best else best
    return best


def peak_of(fn):
    tracemalloc.start()
    tracemalloc.reset_peak()
    fn()
    _c, pk = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return pk


d, m = cases.corpus("skew", 13, "1m")
tb = best_time(lambda: cases.reference([d]), 1)
tn = best_time(lambda: core.parse(iter([d])), 3)
n = sum(b[1] for b in m["blocks"])
print("RATIO ref=%.3f ms mine=%.3f ms ratio=%.2f (need>=20)" % (tb * 1e3, tn * 1e3, tb / tn))
print("mine throughput 1m: %.1f Mvals/s" % (n / tn / 1e6))

for size in ("400k", "1m", "4m"):
    dd, mm = cases.corpus("skew", 10, size)
    core.reset_stats()
    core.parse(iter([dd]))
    al = core.stats()["alloc"]
    pk = peak_of(lambda: core.parse(iter([dd])))
    nv = sum(b[1] for b in mm["blocks"])
    t = best_time(lambda: core.parse(iter([dd])), 3)
    print("size=%s bytes=%d values=%d alloc=%d peak=%d/4096 bulk=%.1f Mv/s"
          % (size, len(dd), nv, al, pk, nv / t / 1e6))
