# 约束映射表（q25_batchjoin）

逐条填写，缺一条即视为该约束未完成。**改动检查脚本或测试 = 约束未完成。**

本次交付只改动/新增：`core/core.py`（实现，原为 `NotImplementedError` 骨架）、
`CONSTRAINT_MAP.md`（本文件）、`measure_extra.py`（复用 `check.py` 测量原语的
补充指标脚本）。`check.py`、`cases.py`、`bench.py` 未做任何修改
（`git status` 仅 `M q25_batchjoin/core/core.py` 与上述新增文件）。

实现入口：`core/__init__.py` 以 `from .core import *` 导出
`parse / reset_stats / stats`，`python3 check.py` 或 `python3 -c "import core;
core.parse([...])"` 均可直接调用。

| 约束 | 代码位置 | 测试 | 运行输出 |
|---|---|---|---|
| 任意切分结果与只读参照逐项一致 | `core/core.py:181 parse()`；流式游标 `core/core.py:88 _Cursor`、跨片段拼接 `take()` `core/core.py:119-141`；热路径零拷贝双精度视图 `core/core.py:250-256`；聚合口径 `core/core.py:291-306` | `check.py:121-134` 切分矩阵：8 个语料（uniform/skew/single/vermix/badseq/extreme/cancel/subnormal，seed=7,4k）× 整块/逐字节/对折/字段边界/随机千组(k=9,seed=1,2,3,5)，每项经 `check.py:57 verify()` 与 `check.py:36 expect_from()`（由语料元数据直接做 `Fraction` 高精度求和）按 `REL=1e-12` 逐项比对 batches/values/weight/total/ratio/codes；`check.py:77-78 cross()` 另调内嵌只读参照 `cases.reference`（`cases.py:145-152`）交叉验证（`check.py:127,228`） | `python3 check.py` 全程无 `FAIL`，末行 `OK batchjoin`，退出码 0（见下方原始输出 ①） |
| 三类版本 / 字段宽度混排且切换后复位 | 宽度选择 `core/core.py:224-227`（`{1:1,2:2,3:4}`，未知版本回退上一已接受版本宽度，与参照 `_lw` 同规则）；按版本独立序号表 `seq_next` `core/core.py:194`，检查条件 `ver == prev_ver and ver in seq_next` `core/core.py:243-244`，接受后 `seq_next[ver]=seq+1` `core/core.py:303-304` | `check.py:17` CASES 含 `vermix`（`cases.py:93-94` 每批 `ver=1+(n%3)`，1/2/4 字节条数字段同流混排）与 `badseq`（`cases.py:95-96` 每 4 批在 ver1/ver2 块间切换，各版本序号独立延续）；二者均跑全部四种切分；换序无关性 `check.py:136-151`（skew,seed=11,1m，正序/逆序/奇偶交错三种打包顺序互相比对并对 `expect_from` 验收）；空片段 `check.py:152-156` | ① 中 `case=vermix ... ratio=0.125537603`、`case=badseq ... ratio=0.125537603` 与同数值语料 uniform 一致；换序三轮 `verify` 与相互 `close` 全部通过，`OK batchjoin` |
| 六类畸形错误编号精确匹配、坏帧后流继续 | 46005 头部不足/基准非法直接 `raise ValueError(46005)`：`core/core.py:204-211`；跳过型码优先级链 46001/46002/46003/46006：`core/core.py:235-244`，记码后 `cur.skip(cnt*8)` 按声明条数跳值区：`core/core.py:246-248` 与 `skip()` `core/core.py:143-152`；46004 非有限值：快速归约哨兵 `_finite_values()` `core/core.py:165-178` + 热路径 `core/core.py:257-262`、跨片段逐值路径 `core/core.py:270-285`，记 46004 后整批丢弃并继续 | `check.py:186-222` 畸形矩阵：(46001,ver=9)、(46002,cnt=0)、(46003,w=0)、(46006,seq=9) 四流均断言 `codes==[code]` 且 `batches==2,values==16,total≈24`（坏批后流继续）；46004（NaN）`check.py:206-208`；46005 两致命 blob（9 字节头；16 字节头但 base=0）`check.py:209-218` 断言 `ValueError.args[0]==46005`；尾部残批 `check.py:219-222` 断言 `batches==1,codes==[]` | ① 畸形矩阵段全部通过（任一不符会打印 `FAIL 畸形码…` 并 `sys.exit(1)`）；额外把四个跳过码拼进同一流（连续与逐字节两种）均得 `codes=[46001,46002,46003,46006]` 且续流结果 `batches=2,values=16,total=24`；46004 逐字节切分后接好批得 `codes=[46004],batches=1,values=4,total=40` |
| 病态数值与高精度参照差 ≤1e-12 | 批取值 C 级精确归约 `math.fsum`（Shewchuk）`core/core.py:172`；全局总量/权重 Neumaier 补偿 `_neumier_add()` `core/core.py:155-162` 与 `core/core.py:296-300`，收尾 `wt=weight+wcomp; tt=total+tcomp` `core/core.py:301-302`；比对容差即检查器 `check.py:27-33`（`REL=1e-12`，亚正规数量级以 `1e-300` 为地板） | `check.py:19` `PATHO=("extreme","cancel","subnormal")`；`check.py:224-228` 三类各 seed=17,4k：逐字节切分对 `expect_from`（Fraction 精确）验收，并整块跑只读参照交叉；五类数值形态另由 CASES 矩阵覆盖等权（uniform/vermix/badseq 权重 1.0+0.5n）、权重跨度 1e-12..1e12（skew，`cases.py:100-101`）、极大极小混排（extreme ±1e300/±5e299/±1e-300）、近零抵消（cancel 1e16 与 -1e16 同流）、次正规（subnormal 5e-324 等） | ① 数值矩阵通过。补充探针（Fraction 期望值）：cancel 期望 `T=-24999999999999544`，本组件 `T=-24999999999999540`，绝对差 4（相对 1.6e-16，容差 ±25）；subnormal `T=-6.3141589538511308e-321` 与高精度取整值完全一致；extreme 相对差 3e-285（容差 ~2e288） |
| 峰值内存 ≤4 KB（4 MB 输入）、缓冲跨调用复用 | 每线程一个 64 字节复用装配缓冲 `_Scratch`/`_scratch()` `core/core.py:71-85`（`threading.local`，跨调用复用，仅创建时 `_STATS["alloc"]+=1`）；热路径不 `join`/不切批/不建取值列表或数组，`memoryview.cast("d")` 零拷贝 `core/core.py:254`；计数器 `reset_stats/stats` `core/core.py:59-67` | `check.py:158-167`：400k/1m/4m 三档 skew seed=10，每档先 `core.reset_stats()` 再单次 `run` 并断言 `stats()["alloc"] <= 1`；`check.py:97-103 peak_of()` 用 `tracemalloc` 测单次调用峰值，断言 `peak <= PEAK_MAX=4096`；常驻不泄漏另见稳定性段 `check.py:253-264` | ② `measure_extra.py` 原始输出：三档 `peak_trace=1104 bytes`（≤4096）；全新进程首档 `alloc_after_reset=1`（仅惰性建一次缓冲），其后两档 `alloc_after_reset=0`（缓冲复用）；`check.py` 内 section 一已预热，三档 reset 后 alloc 均为 0，断言通过 |
| 吞吐 ≥基准 20 倍、规模放大 10 倍退化 ≤10% | 热路径为“少量 struct 头解析 + 每批一次 `memoryview.cast` + 一次 C 级 `math.fsum`”，取值无 Python 逐值循环：`core/core.py:250-256,172`；O(n) 线性、每批固定开销与规模无关 | 吞吐：`check.py:178-184` 在同一份 skew seed=13,4m（4,195,657 B / 522,327 取值）上 `tb=best_time(reference,1)`、`tn=best_time(run,3)`，断言 `tb/tn >= MIN_RATIO=20`；规模：`check.py:106-118 scale_ratio()` 与 `check.py:168-175`（400k↔4m，重复 10 次，7 轮取最优，3 次外重复取 max）断言 `flat=cs/cb >= 0.9`（每字节成本涨幅 ≤10%）；任务书另要求单核 ≥200 万取值/s，由 `bench.py` 打印 `values_per_s` | ② 原始输出：`ref_best=201.878 ms ours_best=5.818 ms ratio=34.70x (gate >= 20) ours=89,785,428 values/s`（为 200 万/s 下限的 44.9 倍）；`flat=1.0255 per_byte_cost_change=-2.6%`（放大 10 倍每取值/每字节成本不升反降）。③ `bench.py`：`bulk ... ms=5.834 values_per_s=89524127`。`check.py` 内置同一闸门通过（否则在打印 bench 前 `FAIL 吞吐比…` 退出） |
| 连续 200 轮不退化、八线程并发一致 | 解析器无任何全局可变解析状态：`parse()` 内全部游标/累加器/码表均为局部变量 `core/core.py:188-306`；唯一跨调用状态是线程私有的复用 scratch（`_TLS` `core/core.py:56,80-85`）与只增计数的 `_STATS`（不参与结果） | 稳定性：`check.py:230-252` uniform seed=19,4k，`thread_time` 测 7×200 轮 burst，再连跑 200 轮后复测，`t_last > 1.35*t_first` 则补测一次仍超才 FAIL；`check.py:253-264` tracemalloc 下 20+200 次调用 + `gc.collect()`，断言常驻增长 `cur2-cur1 <= 4096`。并发：`check.py:266-291` 8 线程 `Barrier(8)`，每线程对 uniform/skew/vermix/badseq 四个 4k 文档各跑 2 轮 `verify`，捕获任何异常并 `fail("并发不一致")` | ① 两次以上完整 `python3 check.py` 重复运行均 `EXIT=0`、末行 `OK batchjoin`（稳定性/并发段无 FAIL）。额外并发探针：8 线程 × 每线程 50 次不同种子随机切分解析，全部断言通过（`8 threads x 50 randomized split parses: OK`）；另测 20 组随机批次洗牌与 Fraction 期望逐项一致（`perm shuffle x20 vs Fraction: OK`） |

## 测量命令与原始输出

环境：Python 3.14.4（`/usr/bin/python3`），Linux WSL2 x86_64，AMD Ryzen 7 9700X。
以下输出为交付时在本工作区实际执行的原始结果（仅去掉无关的 shell 回显前缀）。

### ① 验收（契约 + 错误码 + 资源 + 吞吐 + 稳定性 + 并发）

命令：

```bash
cd q25_batchjoin && python3 check.py
```

原始输出（退出码 0；check 仅在末尾调用 bench 打印指标，任一断言失败会先打印
`FAIL ...` 并 `sys.exit(1)`）：

```
$ cd q25_batchjoin && python3 check.py
case=uniform bytes=4312 batches=16 values=512 alloc=0 ms=0.032 ratio=0.125537603
case=skew bytes=4312 batches=16 values=512 alloc=0 ms=0.023 ratio=-0.0665642181
case=vermix bytes=4324 batches=16 values=512 alloc=0 ms=0.021 ratio=0.125537603
case=badseq bytes=4312 batches=16 values=512 alloc=0 ms=0.026 ratio=0.125537603
bulk bytes=4195657 values=522327 ms=5.942 values_per_s=87904330
done
OK batchjoin
EXIT=0
```

同命令连续重复 2 次均为 `exit=0` / `OK batchjoin`，无 `FAIL` 行。

### ② 资源 / 吞吐 / 规模退化（复用 check.py 测量原语）

命令：

```bash
cd q25_batchjoin && python3 measure_extra.py
```

原始输出：

```
== peak memory / buffer reuse (skew seed=10) ==
400k  bytes=  412803 values= 51389 alloc_after_reset=1 peak_trace=1104 bytes (limit 4096)
1m    bytes= 1049438 values=130645 alloc_after_reset=0 peak_trace=1104 bytes (limit 4096)
4m    bytes= 4195657 values=522327 alloc_after_reset=0 peak_trace=1104 bytes (limit 4096)
== throughput vs read-only reference (skew seed=13, 4m) ==
ref_best=201.878 ms ours_best=5.818 ms ratio=34.70x (gate >= 20) ours=89785428 values/s (floor 2000000)
== 10x scale per-byte cost ratio cs/cb (gate >= 0.9) ==
small_bytes=412803 big_bytes=4195657 repeats=10 flat=1.0255 per_byte_cost_change=-2.6% (allowed <= +10%)
```

说明：`alloc_after_reset=1` 只出现在全新进程的首个规模档——该次调用惰性创建
线程私有复用缓冲一次（`core.stats()["alloc"]` 计数），`check.py` 的断言阈值是
`alloc > 1` 即失败，故合法；同一进程后续调用（以及 `check.py` 内 section 一
预热后的全部规模档）均为 0，证明缓冲跨调用复用、无重复分配。`peak_trace` 为
`tracemalloc` 单次调用峰值（含 `[data]` 入参列表、迭代器、结果字典等全部
Python 分配），1104 B ≪ 4096 B。

### ③ 性能指标（官方 bench）

命令：

```bash
cd q25_batchjoin && python3 bench.py
```

原始输出：

```
case=uniform bytes=4312 batches=16 values=512 alloc=1 ms=0.056 ratio=0.125537603
case=skew bytes=4312 batches=16 values=512 alloc=0 ms=0.027 ratio=-0.0665642181
case=vermix bytes=4324 batches=16 values=512 alloc=0 ms=0.022 ratio=0.125537603
case=badseq bytes=4312 batches=16 values=512 alloc=0 ms=0.021 ratio=0.125537603
bulk bytes=4195657 values=522327 ms=5.834 values_per_s=89524127
done
```

## 组件调用示例

```python
import core

# chunks 可为任意切分的字节片段可迭代对象（允许空片段），也可直接传一段 bytes
result = core.parse([blob])          # -> {"batches", "values", "weight",
                                     #    "total", "ratio", "codes"}
core.reset_stats()
core.stats()                          # -> {"calls": n, "alloc": n}
```

致命错误（头部不足 16 字节或全局基准非有限/非正）抛出 `ValueError`，
`e.args[0] == 46005`；其余五类畸形只在返回值 `codes` 中给出唯一编号
（46001/46002/46003/46004/46006）并跳过对应坏批、继续解析后续流。
