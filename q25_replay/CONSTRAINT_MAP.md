# 约束映射表（q25_replay）

逐条填写，缺一条即视为该约束未完成。**改动检查脚本或测试 = 约束未完成。**

交付实现：`core/core.py`（纯标准库 `math/struct/threading`，无第三方依赖）。
未改动 `check.py` / `cases.py` / `bench.py` 任何一字节（`git status` 中三者无修改）；
新增 `verify_extra.py` 为仓库内补充验收脚本（直接与 `cases.reference` 只读参照做差分并复算门槛）。

运行环境：Linux WSL2 x86_64，`python` = `/home/gyr/.local/bin/python`（Python 3.14.4，GIL 启用，12 核）；
另用 `/usr/bin/python3`（同为 3.14.4）跑过 `check.py`，同样 `OK replay`。

| 约束 | 代码位置 | 测试 | 运行输出 |
|---|---|---|---|
| 任意切分结果与只读参照逐项一致 | 跳帧式流式解析 `core/core.py:159-254`；跨切块定长读取/零拷贝快路径 `core/core.py:104-128`；帧和 `math.fsum(pay.cast("d"))` `core/core.py:217`；与参照同构的动量/分量补偿/总量补偿递推 `core/core.py:220-241`；返回 `params=acc+acomp`、`total=total+tcomp` `core/core.py:247-254` | `check.py` 第一节：9 类语料 × whole/byte/half/fields/random(seed 1,2,3,5) 全部对 `expect_exact`（Fraction 精确递推）`verify`，并 `cross` 调 `cases.reference` 交叉；第二节空输入/空片段；`check.py` 第七节 PATHO 逐字节；`verify_extra.py [1]` 345 场景直接 `core.replay` vs `cases.reference`（含 4 MB 随机千组）；另有 1091 场景全矩阵探针（9 类×4 种子×4 规模×7 切分，含 4 MB 逐字节） | `check.py` 退出 0、末行 `OK replay`（6 次重复 + 系统 python 均通过）；`verify_extra [1]`：`scenarios=345 ... 位一致=5721 (97.54%) 最大相对差=8.80e-15`；1091 场景探针：`max relative diff vs reference: 1.904e-14`、`DIFF OK`；千组切分 4 MB：`maxrel=0.00e+00 OK` |
| 三类版本 / 字段宽度混排且切换后复位 | 宽度选择 `_seq_width` `core/core.py:148-155`（ver=1/2/3 → 1/2/4 字节；未知版本按上一已接受版本宽度，与参照 `_sw` 一致）；序号读取 `core/core.py:191-194`；按版本独立的序号期望字典 `seq_next` `core/core.py:182,245`；版本切换清零全部动量 `core/core.py:220-223`；同版本连续序号检查 `core/core.py:209-212`（切换后首帧不检查） | `check.py` 第三节：`mixedver` seed9 1 MB、half 切分 `verify` + `cross` 参照，并断言 `vers == [1,2,3]`；第一节 mixedver 全切分；`verify_extra [1]/[6]` 含 mixedver 差分与并发 | check 第三节通过（`vers != [1,2,3]` 会 `fail` 退出，实际 `OK replay`）；`bench.py` `case=mixedver ... frames=8 values=512` 与 train 同总量（三版本循环混排）；`verify_extra [6]` mixedver 8 线程一致 |
| 六类畸形错误编号精确匹配、坏帧后流继续 | 43005 头不足 16 字节 `core/core.py:165-166`（`ValueError(43005)`）；43004 K∉[1,16] `core/core.py:169-170`；43003 全局基准非正/NaN/Inf `core/core.py:171-172`；帧级 43001 版本不支持 `core/core.py:198-200`；43002 cnt=0 `core/core.py:201-204`；帧级 43003 scale 非法 `core/core.py:205-207`；43006 序号不连续 `core/core.py:209-212`；跳过型均 `codes.append` 后 `rd.skip(cnt*8)` 续解析（`core/core.py:197,200?` 及 205-212 分支）；尾部残头/残序号/残载荷 `break` 丢弃 `core/core.py:187,193,214-216` | `check.py` 第六节：4 个跳过码向量（hdr+good1+bad+good2）逐码断言 `codes==[code]` 且 `frames==2/values==5/total≈15`；3 个致命 blob 断言 `ValueError.args[0]==code`；截断帧断言 `frames==1,codes==[]`；`verify_extra.py [2]` 同向量断言；边界探针另测 K=0/17/255、base=0/-1/-inf/+inf/NaN、未知版本在 ver2/ver3 之后的宽度回退 | 错误转录：`43001/43002/43003/43006 -> codes=[...] frames=2 values=5 total=15.0`；`fatal 43004/43005/43003 -> ValueError.args[0]=同码`；`truncated tail -> frames=1 codes=[]`；K=1/16 放行、K=0/17/255 均 43004（与参照一致）；base 五类非法均 43003；ver9-after-ver2(w=2)/ver3(w=4) 与参照返回字典 `equal: True`；`verify_extra [2] ... OK` |
| 病态数值与高精度参照差 ≤1e-12 | 帧内求和用 `math.fsum`（Shewchuk 精确补偿、一次舍入，`core/core.py:217`），比参照的逐值 Kahan 变体更接近有理数精确和；g 与递推的浮点运算次序、补偿分支与只读参照逐条对应（`core/core.py:224-241`）；验收容差 `REL=1e-12`、`close` 含 1e-300 地板（`check.py:13,26-32`） | `check.py` 第七节：`extreme/cancel/subnormal/nearconst` seed17 4k **逐字节切分** `verify`（对 Fraction 精确递推 `expect_exact`）+ `cross` 参照；第一节同四 case 的 whole/half/fields/random；`verify_extra [1]` 覆盖这些 case × seed 7/17 × 4k/400k | check 第七节通过（任一超差即 `FAIL ...` 退出）；直接对参照最大相对差：345 场景 `8.80e-15`、1091 全矩阵 `1.904e-14`，均比 1e-12 严 4–5 个数量级；千组切分 train 4m 与参照 `maxrel=0` |
| 峰值内存 ≤4 KB（4 MB 输入）、缓冲跨调用复用 | 无整流/整载荷拷贝：输入 chunk 以 `memoryview` 零拷贝切片（`core/core.py:87,110`）；唯一工作缓冲是每线程一块自适应 `bytearray`（首取 64 B、按需求倍增，上限单帧 2040 B），存于 `threading.local` 跨调用复用 `core/core.py:35,53-64`；跨 chunk 拼装走该缓冲 `core/core.py:113-127`；解析状态全在 `replay` 栈上 | `check.py` 第四节：400k/1m/4m 三档先 `reset_stats`+预热再 `peak_of`（tracemalloc）断言 `peak<=4096`，且 `stats()["alloc"]<=1`；第八节 20+200 次调用后 `cur2-cur1<=4096`；`verify_extra [4][7]`；冷进程首调探针 `peak_fresh.py`（tracemalloc 在首次 replay 前启动）；复用探针 `reuse_err.py` | check 三档 peak 实测均 **1720 B**（限 4096），`alloc=0`（整块输入全程快路径不建缓冲）；`verify_extra [4]` 三档 `1720 B`；冷进程 4m 首调 **2488 B**（结果仍持有）、冷进程逐字节 4k 4050 B（<4096）、热逐字节 2832 B；新线程逐字节首调 `alloc=2`（建 64 B+扩容 512 B），第二次调用 `新增=0`；200 次调用常驻增长 **0 B** |
| 吞吐 ≥基准 20 倍、规模放大 10 倍退化 ≤10% | 按线格式声明长度直接跳帧（每帧仅数次 struct 解包），最热的逐数值求和在 C 层 `math.fsum` 内完成且载荷零拷贝（`core/core.py:104-128,217`）；无 per-value Python 循环、无 numpy 依赖 | `check.py` 第五节：同一份 train seed13 4m，`best_time(reference,2)` vs `best_time(run,3)`，断言 `tb/tn>=20`；第四节 `scale_ratio` 7 轮取最优，断言 `cs/cb>=0.9`（10× 规模每数值成本退化 ≤10%）；`bench.py` 打印 `values_per_s`；`verify_extra [3][5]` 同法复算 | check 第五、四节通过（未触发 `吞吐比 ... 未到 20 倍` / `规模放大 ... 超过 10%`）；实测加速比 `27.73x / 28.56x / 31.69x / 28.16x / 29.51x`（多轮，参照 185–212 ms，本组件 6.5–6.7 ms）；吞吐 `71.4M–80.1M values/s`（要求 ≥20M，裕量 ≥3.5×）；规模比 `small/big=1.006–1.016`（即 10× 后每数值成本不升反略降，门槛 0.9） |
| 连续 200 轮不退化、八线程并发一致 | 无共享可变回放状态：`mom/acc/...` 与 `_Reader` 均为调用内局部；仅 `_STATS` 计数器与 `threading.local` 缓冲按线程隔离（`core/core.py:34-35,159-183`）；`math.fsum` 纯函数；故并发与重复调用结果确定 | `check.py` 第八节：`burst`（7×200 次 thread_time 最优）→ 再 200 次 → 再 burst，`t_last>1.35*t_first` 才补测，仍超则 fail；tracemalloc 常驻增长断言；第九节 `Barrier(8)`，8 线程各跑 2 轮、每轮在 train21/mixedver22/extreme23/badseq24 四份 4k 文档上 `verify` 对期望；`verify_extra [6][7]` 加强为 8 线程×3 轮且逐字节文档参与、用字典 `!=` 做位级一致性比较 | check 第八、九节通过（`OK replay`；并发线程捕获到任何断言/异常会 `fail("并发不一致")`）；`verify_extra [7]`：耗时增长 `0.47%`（阈值 35%）、常驻增长 `0 B`；`verify_extra [6]`：`8 线程并发 x3 轮 ... 结果与单线程完全一致`；独立压测 8 线程×5 轮×(4 文档+逐字节) `errors=none`（41 ms） |

## 测量命令与原始输出

### 命令 1：官方验收（契约 + 错误码 + 资源 + 吞吐 + 稳定性 + 并发，末尾自动跑 bench）

```bash
cd /home/gyr/feedback/uid77088/q25_replay
python check.py ; echo "EXIT=$?"
```

原始输出（成功时 check.py 自身断言静默，末尾是其第十节调用的 `bench.main()`）：

```
case=train bytes=4204 frames=8 values=512 alloc=0 ms=0.025 total=96.3598177
case=skew bytes=4204 frames=8 values=512 alloc=0 ms=0.021 total=1.59670266e-09
case=mixedver bytes=4209 frames=8 values=512 alloc=0 ms=0.015 total=96.3598177
case=badseq bytes=4203 frames=6 values=384 alloc=0 ms=0.013 total=65.0736921
bulk bytes=4195333 values=521475 ms=6.620 values_per_s=78769601
done
OK replay
EXIT=0
```

同一最终代码连续 6 次 `python check.py` 全部 `EXIT=0 / OK replay`；
`/usr/bin/python3 check.py`（Python 3.14.4）同样 `OK replay`，bulk `ms=6.737 values_per_s=77405492`。

### 命令 2：只看指标

```bash
cd /home/gyr/feedback/uid77088/q25_replay
python bench.py
```

原始输出（bulk 为 3 次最优；整机负载下 ms 在 6.5–7.3 间波动，吞吐 71M–80M values/s）：

```
case=train bytes=4204 frames=8 values=512 alloc=0 ms=0.056 total=96.3598177
case=skew bytes=4204 frames=8 values=512 alloc=0 ms=0.029 total=1.59670266e-09
case=mixedver bytes=4209 frames=8 values=512 alloc=0 ms=0.021 total=96.3598177
case=badseq bytes=4203 frames=6 values=384 alloc=0 ms=0.020 total=65.0736921
bulk bytes=4195333 values=521475 ms=7.301 values_per_s=71426409
done
```

`alloc=0` 表示整块输入走 memoryview 快路径、不分配工作缓冲；逐字节等跨块切分才启用每线程复用缓冲（见命令 3 [4]）。

### 命令 3：仓库内补充验收（直接对比只读参照 + 复算全部量化门槛）

```bash
cd /home/gyr/feedback/uid77088/q25_replay
python verify_extra.py ; echo "EXIT=$?"
```

原始输出：

```
[1] 参照差分: scenarios=345 数值分量=5865 位一致=5721 (97.54%) 最大相对差=8.80e-15
[2] 六类错误码 / 坏帧续流 / 尾部残帧: OK
[3] 4MB: 参照 189.1 ms, 本组件 6.62 ms, 加速 28.56x (>=20), 吞吐 78766876 values/s (>=2e7)
[4] 400k 单次峰值 tracemalloc=1720 B (<=4096), 整块快路径 alloc=0
[4] 1m 单次峰值 tracemalloc=1720 B (<=4096), 整块快路径 alloc=0
[4] 4m 单次峰值 tracemalloc=1720 B (<=4096), 整块快路径 alloc=0
[4] 新线程逐字节切分: 首次调用工作缓冲分配计数=2（建缓冲+按需扩容），第二次跨调用复用、新增=0
[5] 10x 规模每数值成本比 small/big=1.0086 (>=0.9)
[6] 8 线程并发 x3 轮（4 类整段文档 + 逐字节文档）结果与单线程完全一致
[7] 200 轮稳定性: burst 首次 0.0023s 末次 0.0023s 耗时增长 0.47% (上限 35%)
[7] 200 次调用后常驻分配增长 0 B (上限 4096)
VERIFY_EXTRA OK
EXIT=0
```

### 命令 4：更宽的独立差分 / 资源探针（开发期脚本，位于 /tmp/q25_scratch）

```bash
python /tmp/q25_scratch/diff.py        # 1091 场景全矩阵：9 类语料×种子 7/13/17/19×4k/400k/1m/(train/mixedver/badseq 4m)×7 切分
python /tmp/q25_scratch/peak_fresh.py whole4m   # 独立进程、tracemalloc 先于首次 replay 启动
python /tmp/q25_scratch/peak_fresh.py byte4k
python /tmp/q25_scratch/extra.py       # 随机千组(1000 cuts) + 缓冲复用 + 8 线程压力
python /tmp/q25_scratch/reuse_err.py   # 错误码逐向量转录 + 复用计数
```

关键原始输出：

```
scenarios compared: 1091
numeric components: 18547, bit-exact vs reference: 18043 (97.28%)
max relative diff vs reference: 1.904e-14
DIFF OK

FRESH whole4m: peak=2488 bytes current_while_result_held=1288 frames=2045 values=521475 alloc=0
WARM  whole4m: peak=1960 bytes alloc=0 same_result=True
FRESH byte4k: peak=4050 bytes current_while_result_held=1729 frames=8 values=512 alloc=2
WARM  byte4k: peak=2832 bytes alloc=2 same_result=True

THOUSAND-CUT 1m   k=1000 chunks=1001 ref=46.7ms  core=2.21ms maxrel=0.00e+00 OK
THOUSAND-CUT 4m   k=1000 chunks=1001 ref=189.2ms core=7.98ms maxrel=0.00e+00 OK
THOUSAND-CUT 400k k=1000 chunks=1001 ref=18.3ms  core=1.03ms maxrel=0.00e+00 OK
REUSE byte-call#1 alloc=2 byte-call#2 alloc=2 byte-call#3 alloc=2 whole-call alloc=2
CONCURRENCY 8 threads x 5 rounds x (4 whole docs + byte doc) 41 ms errors=none
EXTRA OK

skip-code 43001 -> codes=[43001] frames=2 values=5 total=15.0
skip-code 43002 -> codes=[43002] frames=2 values=5 total=15.0
skip-code 43003 -> codes=[43003] frames=2 values=5 total=15.0
skip-code 43006 -> codes=[43006] frames=2 values=5 total=15.0
fatal 43004 -> ValueError.args[0]=43004
fatal 43005 -> ValueError.args[0]=43005
fatal 43003 -> ValueError.args[0]=43003
truncated tail -> frames=1 codes=[] (残帧丢弃)
```

## 结论

七条约束全部由 `check.py` 验收通过（`OK replay`，退出码 0，多轮与双解释器复现），
并由 `verify_extra.py` 与上述独立差分探针给出直接对参照/高精度 oracle 的量化证据：
任意切分末态一致（最大相对差 ≤1.9e-14 ≪ 1e-12，绝大多数分量位一致）、
三宽度混排与切换复位正确、六类错误码精确且坏帧后续流、五类病态数值达标、
实测峰值 1720 B（验收口径）/2488 B（冷进程全量输入口径）≤4 KB 且缓冲线程内跨调用复用、
单核约 71M–80M values/s（≥20M 目标 3.5 倍以上）、对只读参照加速约 28–32 倍（≥20）、
10× 规模每数值成本比 ≈1.01（退化 ≈0%，限 ≤10%）、200 轮耗时增长 ≤0.5% 且常驻零增长、
8 线程结果与单线程逐项一致。
