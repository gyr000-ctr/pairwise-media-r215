"""补充测量：复用 check.py 的测量原语，打印约束映射表所需的原始指标。

不参与验收（验收入口仍是 check.py）；运行：python3 measure_extra.py
"""
import sys

import check
import core
import cases


def main():
    print("== peak memory / buffer reuse (skew seed=10) ==")
    for size in ("400k", "1m", "4m"):
        data, meta, exp = check.expect_of("skew", 10, size)
        core.reset_stats()
        check.verify(check.run([data]), exp, "scale/" + size)
        alloc = core.stats()["alloc"]
        peak = check.peak_of(lambda: check.run([data]))
        print("%-5s bytes=%8d values=%6d alloc_after_reset=%d "
              "peak_trace=%d bytes (limit %d)"
              % (size, len(data), meta["values"], alloc, peak, check.PEAK_MAX))

    print("== throughput vs read-only reference (skew seed=13, 4m) ==")
    data, meta, exp = check.expect_of("skew", 13, "4m")
    tb = check.best_time(lambda: cases.reference([data]), 1)
    tn = check.best_time(lambda: check.run([data]), 3)
    print("ref_best=%.3f ms ours_best=%.3f ms ratio=%.2fx (gate >= %.0f) "
          "ours=%.0f values/s (floor 2000000)"
          % (tb * 1e3, tn * 1e3, tb / max(tn, 1e-9), check.MIN_RATIO,
             meta["values"] / tn))

    print("== 10x scale per-byte cost ratio cs/cb (gate >= 0.9) ==")
    small, _, _ = check.expect_of("skew", 10, "400k")
    big, _, _ = check.expect_of("skew", 10, "4m")
    nsm = max(1, int(len(big) / len(small)))
    flat = 0.0
    for _ in range(3):
        flat = max(flat, check.scale_ratio(small, nsm, big, len(small), len(big)))
    print("small_bytes=%d big_bytes=%d repeats=%d flat=%.4f "
          "per_byte_cost_change=%+.1f%% (allowed <= +10%%)"
          % (len(small), len(big), nsm, flat, 100.0 * (1.0 - flat)))


if __name__ == "__main__":
    main()
