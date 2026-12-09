"""q25_replay 补充验收：直接把 core.replay 与仓库内只读参照 cases.reference
在完整切分矩阵上逐项比对，并复算任务书的量化门槛。

不改动 check.py / cases.py / bench.py；运行：
    cd q25_replay && python verify_extra.py
全部断言通过时末尾打印 VERIFY_EXTRA OK。
"""
import gc
import random
import sys
import threading
import time
import tracemalloc

import cases
import core

REL = 1e-12
fails = []


def relerr(a, b):
    m = max(abs(a), abs(b), 1e-300)
    return abs(a - b) / m


def cmp_against_reference(parts, tag):
    ref = cases.reference(parts)
    got = core.replay(iter(parts))
    if got["frames"] != ref["frames"] or got["values"] != ref["values"]:
        fails.append("%s 计数不一致 got=(f=%s,v=%s) ref=(f=%s,v=%s)"
                     % (tag, got["frames"], got["values"], ref["frames"], ref["values"]))
        return 0.0, 0, 0
    if list(got["codes"]) != list(ref["codes"]):
        fails.append("%s 错误码不一致 %r vs %r" % (tag, got["codes"], ref["codes"]))
    mx = 0.0
    bit = 0
    tot = 0
    for key in ("params", "mom"):
        for a, b in zip(got[key], ref[key]):
            tot += 1
            if a == b:
                bit += 1
            mx = max(mx, relerr(a, b))
            if relerr(a, b) > REL:
                fails.append("%s %s 分量超差 %r vs %r" % (tag, key, a, b))
    tot += 1
    if got["total"] == ref["total"]:
        bit += 1
    mx = max(mx, relerr(got["total"], ref["total"]))
    if mx > REL:
        fails.append("%s total 超差" % tag)
    return mx, bit, tot


def split_modes(data, meta):
    yield "whole", [data]
    yield "byte", [data[i:i + 1] for i in range(len(data))]
    yield "half", cases.split(data, "half", starts=meta["starts"])
    yield "fields", cases.split(data, "fields", starts=meta["starts"])
    for s in (1, 2, 3, 5):
        yield "random%d" % s, cases.split(data, "random", seed=s, k=7,
                                          starts=meta["starts"])


def main():
    # 1) 直接与只读参照逐项比对：九类语料 × 多种子 × 多规模 × 七种切分
    scenarios = 0
    max_rel = 0.0
    bit = tot = 0
    for case in cases.CASES:
        for seed in (7, 17):
            for size in ("4k", "400k"):
                data, meta = cases.corpus(case, seed, size)
                for mode, parts in split_modes(data, meta):
                    mx, b, t = cmp_against_reference(parts, "%s/s%d/%s/%s"
                                                     % (case, seed, size, mode))
                    scenarios += 1
                    max_rel = max(max_rel, mx)
                    bit += b
                    tot += t
    for case in ("train", "mixedver", "badseq"):
        data, meta = cases.corpus(case, 7, "1m")
        for mode, parts in split_modes(data, meta):
            mx, b, t = cmp_against_reference(parts, "%s/s7/1m/%s" % (case, mode))
            scenarios += 1
            max_rel = max(max_rel, mx)
            bit += b
            tot += t
    # 随机千组切分（4 MB）
    data, meta = cases.corpus("train", 32, "4m")
    rnd = random.Random(99)
    cuts = sorted(rnd.sample(range(1, len(data)), 1000))
    parts, prev = [], 0
    for c in cuts + [len(data)]:
        if c > prev:
            parts.append(data[prev:c])
        prev = c
    mx, b, t = cmp_against_reference(parts, "train/s32/4m/thousand")
    scenarios += 1
    max_rel = max(max_rel, mx)
    bit += b
    tot += t
    print("[1] 参照差分: scenarios=%d 数值分量=%d 位一致=%d (%.2f%%) 最大相对差=%.2e"
          % (scenarios, tot, bit, 100.0 * bit / max(1, tot), max_rel))

    # 2) 六类畸形错误码 + 坏帧后继续 + 残帧丢弃
    hdr = cases.corpus("empty", 3, "4k")[0]
    good1 = cases.frame(1, 3, 1.0, 1, [1.0, 2.0, 3.0])
    good2 = cases.frame(1, 2, 1.0, 2, [4.0, 5.0])
    for code, bad in (
        (43001, cases.frame(9, 2, 1.0, 1, [7.0, 8.0])),
        (43002, cases.frame(1, 0, 1.0, 2, [])),
        (43003, cases.frame(1, 2, 0.0, 2, [7.0, 8.0])),
        (43006, cases.frame(1, 2, 1.0, 9, [7.0, 8.0])),
    ):
        got = core.replay([hdr + good1 + bad + good2])
        assert list(got["codes"]) == [code], (code, got["codes"])
        assert got["frames"] == 2 and got["values"] == 5
        assert abs(got["total"] - 15.0) <= 1e-12
    for code, blob in ((43004, b"\x00" * 4 + hdr[4:]),
                       (43005, hdr[:9]),
                       (43003, hdr[:8] + b"\x00" * 8)):
        try:
            core.replay([blob])
            raise AssertionError("code %d 未抛出" % code)
        except ValueError as e:
            assert e.args and e.args[0] == code, (code, e.args)
    trunc = hdr + good1 + cases.frame(1, 3, 1.0, 2, [1.0, 2.0, 3.0])[:-5]
    got = core.replay([trunc])
    assert got["frames"] == 1 and not got["codes"]
    print("[2] 六类错误码 / 坏帧续流 / 尾部残帧: OK")

    # 3) 吞吐与 20x 参照比（与 check.py 同一测量方法）
    data, meta = cases.corpus("train", 13, "4m")

    def best(fn, rounds):
        b = 1e18
        for _ in range(rounds):
            t0 = time.perf_counter()
            fn()
            b = min(b, time.perf_counter() - t0)
        return b

    tb = best(lambda: cases.reference([data]), 2)
    tn = best(lambda: core.replay([data]), 3)
    ratio = tb / tn
    vps = meta["values"] / tn
    print("[3] 4MB: 参照 %.1f ms, 本组件 %.2f ms, 加速 %.2fx (>=20), 吞吐 %.0f values/s (>=2e7)"
          % (tb * 1e3, tn * 1e3, ratio, vps))
    assert ratio >= 20.0 and vps >= 2e7

    # 4) 峰值内存（check.py peak_of 同法）与缓冲复用
    for size in ("400k", "1m", "4m"):
        d, _m = cases.corpus("train", 10, size)
        core.reset_stats()
        core.replay([d])
        tracemalloc.start()
        tracemalloc.reset_peak()
        core.replay([d])
        _cur, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        assert peak <= 4096, (size, peak)
        assert core.stats()["alloc"] == 0
        print("[4] %s 单次峰值 tracemalloc=%d B (<=4096), 整块快路径 alloc=%d"
              % (size, peak, core.stats()["alloc"]))
    d4k, _ = cases.corpus("train", 7, "4k")
    byte_parts = [d4k[i:i + 1] for i in range(len(d4k))]
    core.reset_stats()
    box = {}

    def reuse_worker():
        core.replay(iter(byte_parts))
        box["a1"] = core.stats()["alloc"]
        core.replay(iter(byte_parts))
        box["a2"] = core.stats()["alloc"]

    rt = threading.Thread(target=reuse_worker)  # 全新线程 -> 全新 thread-local 缓冲
    rt.start()
    rt.join()
    a1, a2 = box["a1"], box["a2"]
    assert a1 >= 1 and a2 == a1, (a1, a2)
    print("[4] 新线程逐字节切分: 首次调用工作缓冲分配计数=%d（建缓冲+按需扩容），"
          "第二次跨调用复用、新增=%d" % (a1, a2 - a1))

    # 5) 规模放大 10 倍每数值成本退化 <=10%
    small, sm = cases.corpus("train", 10, "400k")
    big, bm = cases.corpus("train", 10, "4m")
    nsm = max(1, int(bm["values"] / sm["values"]))
    cs = cb = 1e18
    for _ in range(7):
        t0 = time.perf_counter()
        for _ in range(nsm):
            core.replay([small])
        cs = min(cs, (time.perf_counter() - t0) / (nsm * sm["values"]))
        t0 = time.perf_counter()
        core.replay([big])
        cb = min(cb, (time.perf_counter() - t0) / bm["values"])
    flat = cs / cb
    print("[5] 10x 规模每数值成本比 small/big=%.4f (>=0.9)" % flat)
    assert flat >= 0.9

    # 6) 八线程并发与单线程逐项一致（含逐字节切分文档）
    docs = []
    for case, seed in (("train", 21), ("mixedver", 22), ("extreme", 23), ("badseq", 24)):
        d, _m = cases.corpus(case, seed, "4k")
        docs.append((d, core.replay([d])))
    cancel_doc = cases.corpus("cancel", 25, "4k")[0]
    bc = [cancel_doc[i:i + 1] for i in range(len(cancel_doc))]
    base_byte = core.replay(iter(bc))
    errors = []
    barrier = threading.Barrier(8)

    def work(k):
        try:
            barrier.wait()
            for r in range(3):
                d, base = docs[(k + r) % len(docs)]
                if core.replay([d]) != base:
                    errors.append("thread %d whole mismatch" % k)
                if core.replay(iter(bc)) != base_byte:
                    errors.append("thread %d byte mismatch" % k)
        except Exception as e:  # noqa: BLE001
            errors.append("thread %d %r" % (k, e))

    ts = [threading.Thread(target=work, args=(k,)) for k in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors, errors
    print("[6] 8 线程并发 x3 轮（4 类整段文档 + 逐字节文档）结果与单线程完全一致")

    # 7) 连续 200 轮不退化、常驻分配不增长（check.py 第八节同法）
    d, _m = cases.corpus("train", 19, "4k")

    def burst(rounds=7, n=200):
        best = 1e18
        for _ in range(rounds):
            t0 = time.thread_time()
            for _ in range(n):
                core.replay([d])
            best = min(best, time.thread_time() - t0)
        return best

    t_first = burst()
    for _ in range(200):
        core.replay([d])
    t_last = burst()
    growth = t_last / t_first - 1.0
    print("[7] 200 轮稳定性: burst 首次 %.4fs 末次 %.4fs 耗时增长 %.2f%% (上限 35%%)"
          % (t_first, t_last, 100.0 * growth))
    assert growth <= 0.35
    tracemalloc.start()
    for _ in range(20):
        core.replay([d])
    gc.collect()
    c1 = tracemalloc.get_traced_memory()[0]
    for _ in range(200):
        core.replay([d])
    gc.collect()
    c2 = tracemalloc.get_traced_memory()[0]
    tracemalloc.stop()
    print("[7] 200 次调用后常驻分配增长 %d B (上限 4096)" % (c2 - c1))
    assert c2 - c1 <= 4096

    gc.collect()
    if fails:
        print("FAILURES:")
        for f in fails[:20]:
            print(" -", f)
        sys.exit(1)
    print("VERIFY_EXTRA OK")


if __name__ == "__main__":
    main()
