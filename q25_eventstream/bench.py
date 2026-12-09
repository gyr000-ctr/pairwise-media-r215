import time

import cases
import core


def main():
    for case in ("fixed", "var", "wide", "mixed", "vermix", "badseq"):
        data, meta = cases.corpus(case, 11, "4k")
        core.reset_stats()
        t0 = time.perf_counter()
        got = core.parse([data])
        dt = (time.perf_counter() - t0) * 1e3
        st = core.stats()
        print("case=%s bytes=%d events=%d kinds=%s alloc=%d ms=%.3f sum=%.9g codes=%d"
              % (case, len(data), got["events"], got["kinds"], st["alloc"], dt,
                 got["sum"], len(got["codes"])))
    data, meta = cases.corpus("mixed", 12, "4m")
    best = None
    for _ in range(3):
        t0 = time.perf_counter()
        core.parse([data])
        dt = time.perf_counter() - t0
        best = dt if best is None or dt < best else best
    print("bulk bytes=%d events=%d ms=%.3f MiB_per_s=%.1f"
          % (len(data), meta["values"], best * 1e3, len(data) / best / (1 << 20)))
    print("done")


if __name__ == "__main__":
    main()
