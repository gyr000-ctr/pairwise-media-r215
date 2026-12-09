import time

import cases
import core


def main():
    for case in ("uniform", "skew", "vermix", "badseq"):
        data, meta = cases.corpus(case, 11, "4k")
        core.reset_stats()
        t0 = time.perf_counter()
        got = core.parse([data])
        dt = (time.perf_counter() - t0) * 1e3
        st = core.stats()
        print("case=%s bytes=%d batches=%d values=%d alloc=%d ms=%.3f ratio=%.9g"
              % (case, len(data), got["batches"], got["values"], st["alloc"], dt,
                 got["ratio"]))
    data, meta = cases.corpus("skew", 12, "4m")
    best = None
    for _ in range(3):
        t0 = time.perf_counter()
        core.parse([data])
        dt = time.perf_counter() - t0
        best = dt if best is None or dt < best else best
    print("bulk bytes=%d values=%d ms=%.3f values_per_s=%.0f"
          % (len(data), meta["values"], best * 1e3, meta["values"] / best))
    print("done")


if __name__ == "__main__":
    main()
