import time

import cases
import core


def main():
    for case in ("uniform", "skew", "nearconst", "tiny"):
        data, meta = cases.corpus(case, 11, "4k")
        core.reset_stats()
        t0 = time.perf_counter()
        got = core.parse([data])
        dt = (time.perf_counter() - t0) * 1e3
        st = core.stats()
        print("case=%s bytes=%d blocks=%d alloc=%d ms=%.3f spread0=%.9g"
              % (case, len(data), len(meta["blocks"]), st["alloc"], dt,
                 got["spread"][0]))
    data, meta = cases.corpus("skew", 12, "4m")
    best = None
    for _ in range(3):
        t0 = time.perf_counter()
        core.parse([data])
        dt = time.perf_counter() - t0
        best = dt if best is None or dt < best else best
    n = sum(b[1] for b in meta["blocks"])
    print("bulk bytes=%d values=%d ms=%.3f values_per_s=%.0f"
          % (len(data), n, best * 1e3, n / best))
    print("done")


if __name__ == "__main__":
    main()
