# 约束映射表（q25_estimator）

逐条填写，缺一条即视为该约束未完成。**改动检查脚本或测试 = 约束未完成。**

> 交付物：`core/core.py`（唯一被修改的既有文件；`check.py / cases.py / bench.py` 未改动，
> 可用 `git diff --name-only -- q25_estimator/check.py q25_estimator/cases.py q25_estimator/bench.py` 验证为空）。
> 运行环境：Python 3.14.4（`/home/gyr/.local/bin/python` 与 `python3` 同版本），
> Linux x86_64，AMD Ryzen 7 9700X。所有命令均在 `q25_estimator/` 目录下执行。
> 额外的对抗/差分验证脚本与输出保存在 `verification/`（`fuzz.py`、`metrics.py`）。

| 约束 | 代码位置 | 测试 | 运行输出 |
|---|---|---|---|
| 任意切分结果与只读参照逐项一致 | `core/core.py:403 parse` 按片段数分流：单段热路径 `_parse_contiguous` (`core/core.py:280`) 直接在原字节上按偏移解析；多片段 `_parse_fragmented` (`core/core.py:327`) 滚动重组。块矩 `_block_moments` (`core/core.py:159`)、合并 `_merge` (`core/core.py:184`)、收尾 `_finalize` (`core/core.py:237`) 两条路径共用，解码同一批 f64 位模式，故切分只改变分帧、不改变运算序列。高精度期望来自 `check.py:44 expect_exact`（`Fraction` 精确有理数 + Decimal 60 位 sqrt），只读参照为 `cases.py:118 reference`（内嵌 zlib/base64 源码） | `check.py:147-161` 对 7 个 CASES 跑 whole/half/fields/random(seed=1,2,3,5,k=9)/逐字节，并 `check.py:103 cross` 调只读参照；`check.py:77 verify` 逐项比对 count/w/mean/spread/codes。另用 `verification/fuzz.py [1]` 对 8 案例 × seed 0..20 × 全部切分对 Fraction 参照校验，并断言各切分结果 `array.tobytes()` 逐位相同 | `python check.py` 退出码 0，末尾打印 `OK estimator`（见下“原始输出 A”）。fuzz 精度（最大相对误差，阈值 1e-12）：uniform 2.44e-15、skew 3.88e-16、single 8.80e-16、extreme 3.40e-16、cancel/nearconst 3.88e-16、tiny 1.62e-19；`FUZZ ALL PASS` |
| 三类版本 / 字段宽度混排且切换后复位 | 线格式字段宽度：16B 头含 4×u32；块头 28B = u16 key + u16 cnt + 3×f64（`core/core.py:52-64` 常量、`:297-302`/`:374-379` 解包）。`cases.py:94 split(mode="fields")` 在每个块起始 +1,2,3,9,10,11,17,18,25 处切分，切点横跨 u16/u32/f64 各字段宽度；跨片记录由滚动 `bytearray` + 游标重组（`core/core.py:327-400`），跳过型坏块的跨片 `cnt*8` 丢弃用 `skip` 计数（状态声明 `:339`、跨片丢弃分支 `:356-363`）。每次 `parse` 经 `_get_state` (`:115`) 调 `_State.reset` (`:105`) 把线程本地 7 个定长 array 全部清零，调用间不残留；`reset_stats` (`:80`) 复位计数器 | `check.py:155-159` half/fields/random 矩阵；`check.py:160-161` 4k 全逐字节；`check.py:164-172` empty 头与每 29 字节插入空片段。`verification/fuzz.py [2]` 对每个 ≤4000B 定制流枚举**每一个单切点** `[data[:i], data[i:]]` 并与 whole 做逐位签名比较 | check 退出 0；fuzz 全部定制形态打印 `cuts_ok`，逐切点比较无一处不一致；空输入返回全 0 四元组 + `codes=[]`（check 第二节通过） |
| 六类畸形错误编号精确匹配、坏帧后流继续 | 错误码常量 `core/core.py:59-64`（45001–45006）。校验顺序与参照一致（key→cnt→w 取首个命中）：连续路径 `:297-314`、碎片路径 `:374-392`；45004 在偏差有限性检查 `_block_moments:171`（NaN/±Inf 落在 `(-inf,inf)` 外即抛）；45005 键个数 ∉[1,64]：`:287` 与 `:351`；45006 头不足 16B：`:284` 与 `:399`。45001/2/3 仅 `codes.append(code)` 后按**声明** `cnt*8` 跳过偏差区继续解析（cnt=0 跳 0）；45004/5/6 直接 `raise ValueError(code)`（`e.args[0]==code`） | `check.py:202-227`：45001/2/3 各构造 `head+good+bad+good`，断言 `codes==[code]` 且键 1 条数 `count[1]==64`（坏块后两块 good 均计入，流继续）；45004（第 2 个偏差为 NaN）、45005（头首 u32=0）、45006（`head[:9]`）断言抛 `ValueError` 且编号精确。`verification/fuzz.py [3]` 另做 240 组结构化随机畸形流 + 60 组随机字节，与 `cases.reference` 做结局/错误码/切分一致性差分 | check 第五节全部通过（否则 `FAIL 畸形码 …` 并退出 1）；fuzz 输出 `differential iterations completed: 240 (outcome/codes/split parity hard)`，60 组随机字节头部码 parity 全过；八线程并发段亦覆盖正常流 |
| 病态数值与高精度参照差 ≤1e-12 | 抗病态数值设计：① 方差在尺度归一化坐标累加，锚点 `R=max|s|`，平方项 `w·(s/R)²·m2u` 与合并修正 `(Wk·Wb/W)·(δ/R)²` 均不直接平方 1e-303/次正规量（`_merge:184-235`，锚点提升与归一化合并在 `:212-235`），收尾 `spread=R·sqrt(Q/W)` (`:256`)，次正规尺度结果为非零次正规浮点；② 报告均值走仿射分桶 `(ΣWb·c + Σw·s·Σu)/W`（分量累加 `TC/TD :199-200`，还原 `:250`），±1e150 大中心跨块抵消不被块均值舍入污染；③ 块内 `su2-su²/n` 遇抵消异常时 `_stable_m2` (`:139`) 用 fsum 均值 + 两遍中心化，整块同值严格返回 0；④ 合并修正恒非负，Q 不会因抵消变负。容差判定 `check.py:28-34 close`（相对 1e-12，带 1e-300 下限） | `check.py:19` `REL=1e-12`、`:229-233` 对 extreme/cancel/nearconst/tiny 跑 byte 切分并 `cross` 只读参照；精度期望 `expect_exact` 用 `Fraction(float)` 取二进制浮点的精确有理值。`verification/fuzz.py [1][2]` 额外覆盖权重 1e-12↔1e12 同键混排、中心 ±1e150 同键异号块、`s=5e-324/1e-320/…` 次正规、偏差近常数（step 1e-12/1e-10/1e-8）与常数偏差 | 官方 check 第六节通过。fuzz 最大相对误差：四类 PATHO 的 4k 语料 ≤ 3.4e-16；`extreme/400k`（同键两块中心 +1e150/−1e150）3.57e-14；`tiny/400k` 4.37e-18；定制次正规尺度 8.10e-20（spread=5.74e-304 量级，见 bench 输出 `tiny spread0=5.74232018e-304`）；近常数偏差最严苛档 4.65e-14（<1e-12）；常数偏差 spread 严格 0 |
| 峰值内存 ≤4 KB（4 MB 输入）、缓冲跨调用复用 | 热路径对单段输入零拷贝：`_decode_region` (`:266`) 用 `memoryview(buf)[vp:vp+n].cast('d')` 直接解释原字节（小端 x86），不复制 4MB、不按值建 array；热循环不产生每值存活对象。逐键状态为 7 个长度 64 的紧凑 `array`（`_State:91-109`，约 4KB  backing 总量），存于 `threading.local`（`_TLS :77`）并在导入时于主线程预建一次（`_get_state()` 调用 `:127`），每次调用 `reset()` (`:105`) 原位清零复用；调用期只新分配 4 个结果 array + 结果 dict (`_finalize:237-263`)。碎片路径的滚动 `bytearray` 同样线程本地复用（`_rolling_buffer:130`）、高水位 ≤ 最大块（512×8+28=4124B） | `check.py:123-129 peak_of`（`tracemalloc.start/reset_peak` 后单次调用取峰值）；`check.py:175-183` 对 400k/1m/4m 三档先 `reset_stats()+run` 再断言 `stats()["alloc"]<=1`，随后 `peak_of` 断言 `peak<=4096`；`check.py:258-269` 连续 20+200 轮后 `gc.collect` 比较常驻增长 ≤4096 | `verification/metrics.py`（复用 check 的 `peak_of` 方法）实测三档 `peak=2752/4096`（与输入规模无关）、reset 后单次 run `alloc=0`（复用预建状态，未再分配）；官方 check 第三节、第七节均通过（若超限会打印 `FAIL … 峰值分配 … 超过 4096` 并退出 1） |
| 吞吐 ≥基准 20 倍、规模放大 10 倍退化 ≤10% | 热循环 `_block_moments` (`:159-188`) 单遍完成 `su`/`su2` 累加与有限性判断，每值仅少量浮点运算；块级矩 + 每块一次 O(键) 合并，避免参照“每字节 append 到 vbuf + 每值元组整体替换 + 每值 `_estimate`/`math.sqrt`”的开销（参照见 `cases.py` 内嵌源码 `reference/_feed/_estimate`）。解析用 `struct.Struct.unpack_from` 读定长头、`memoryview.cast('d')` 批量解释偏差；纯标准库（`struct/array/math/threading`），无外部依赖 | `check.py:193-200` 用同一 `skew seed13 "1m"` 语料：`tb=best_time(cases.reference,[data],1)`、`tn=best_time(run,[data],3)`，断言 `tb/tn>=20`；`check.py:132-144 scale_ratio` 以 400k（nsm=10 次）与 4m 按字节计单位成本，7 轮取最优，外层 3 次取 max，断言 `flat>=0.9`（退化 ≤10%）；`bench.py:18-28` 打印 4m `values_per_s`（任务绝对门槛 200 万/s） | `verification/metrics.py` 按 check 同法实测（最终代码）：`RATIO ref=123.867 ms mine=3.811 ms ratio=32.50 (need>=20)`（另两轮 34.56、31.50，均 ≥20）；1m 约 34.3 M 值/s。`python bench.py` 4m：`values=521216 ms=14.645 values_per_s=35590444`（多次运行 35.3–36.9 M/s，约为 200 万/s 门槛的 17 倍以上）；400k→4m 吞吐 34.1→34.3 Mv/s（每值成本涨幅约 0，check `flat` 断言通过） |
| 连续 200 轮不退化、八线程并发一致 | 无跨调用累积：TLS 状态每轮 `reset()` 原位清零，返回的结果 array 为本次私有、调用方释放后即回收；计数器仅 `calls/alloc`。并发安全来自每线程独立 `_State` 与滚动缓冲（`_TLS` 于 `core/core.py:77`，`_get_state :115-122`、`_rolling_buffer :130-137`），模块级无可变共享累加状态；`_STATS` 计数的自增在 GIL 下仅作观测 | `check.py:235-257` `burst(7,200)` 用 `time.thread_time` 比较首轮与 200 轮后的最优耗时（`t_last<=1.35*t_first`，含一次补测）；`:258-269` tracemalloc 20+200 轮常驻增长；`:271-296` 8 线程 `Barrier(8)` 各跑 2 轮、轮换 4 份语料（uniform21/skew22/tiny23/cancel24），每线程 `verify` 与单线程期望逐项一致。`verification/fuzz.py [4][5]` 另做 8 线程 ×4 轮 ×6 文档逐位比对与“保留 r1 再 parse r2，r1 不变”的结果私有性测试 | 官方 check 第七、八节通过（连续两次完整运行退出码均为 0）；fuzz 输出 `8 threads x 4 rounds all bit-identical to single-thread` 与 `retained arrays stable across subsequent calls` |

## 测量命令与原始输出

命令 1（验收，README 指定）：

```bash
cd /home/gyr/feedback/uid77090/q25_estimator
python check.py ; echo "EXIT=$?"
```

原始输出（`python` = `/home/gyr/.local/bin/python`，Python 3.14.4；连续多次运行退出码均为 0；
check 成功路径只打印第九节 `bench.main()` 与结尾 `OK estimator`，前八节全部断言静默通过）：

```
case=uniform bytes=4276 blocks=15 alloc=0 ms=0.062 spread0=0.574232018
case=skew bytes=4276 blocks=15 alloc=0 ms=0.034 spread0=574.232018
case=nearconst bytes=4276 blocks=15 alloc=0 ms=0.031 spread0=574.232018
case=tiny bytes=4276 blocks=15 alloc=0 ms=0.030 spread0=5.74232018e-304
bulk bytes=4198248 values=521216 ms=14.645 values_per_s=35590444
done
OK estimator
EXIT=0
```

`python3 check.py` 另一次最终交付代码运行（`/tmp/est_work/check_delivered.txt`）：

```
case=uniform bytes=4276 blocks=15 alloc=0 ms=0.040 spread0=0.574232018
case=skew bytes=4276 blocks=15 alloc=0 ms=0.031 spread0=574.232018
case=nearconst bytes=4276 blocks=15 alloc=0 ms=0.029 spread0=574.232018
case=tiny bytes=4276 blocks=15 alloc=0 ms=0.029 spread0=5.74232018e-304
bulk bytes=4198248 values=521216 ms=14.184 values_per_s=36745570
done
OK estimator
```

命令 2（指标）：

```bash
cd /home/gyr/feedback/uid77090/q25_estimator
python bench.py
python verification/metrics.py
```

`bench.py` 原始输出（一次运行）：

```
case=uniform bytes=4276 blocks=15 alloc=0 ms=0.058 spread0=0.574232018
case=skew bytes=4276 blocks=15 alloc=0 ms=0.035 spread0=574.232018
case=nearconst bytes=4276 blocks=15 alloc=0 ms=0.031 spread0=574.232018
case=tiny bytes=4276 blocks=15 alloc=0 ms=0.031 spread0=5.74232018e-304
bulk bytes=4198248 values=521216 ms=14.766 values_per_s=35297745
done
```

`verification/metrics.py`（严格复用 check 的 `best_time/peak_of` 方法与
skew seed13 "1m" 吞吐语料；最终交付代码）原始输出：

```
RATIO ref=123.867 ms mine=3.811 ms ratio=32.50 (need>=20)
mine throughput 1m: 34.3 Mvals/s
size=400k bytes=412416 values=51200 alloc=0 peak=2752/4096 bulk=34.1 Mv/s
size=1m bytes=1051636 values=130560 alloc=0 peak=2752/4096 bulk=35.4 Mv/s
size=4m bytes=4198248 values=521216 alloc=0 peak=2752/4096 bulk=34.3 Mv/s
```

命令 3（额外对抗/差分/并发验证，脚本在 `verification/fuzz.py`，仅依赖标准库与本目录
`cases/check/core`）：

```bash
cd /home/gyr/feedback/uid77090/q25_estimator
python verification/fuzz.py ; echo "FUZZ_EXIT=$?"
```

原始输出尾部与关键精度行（完整日志见运行终端；脚本退出码 0）：

```
[1] generated corpora vs Fraction oracle
  case=uniform    max_rel=2.442e-15
  case=skew       max_rel=3.879e-16
  case=single     max_rel=8.802e-16
  case=empty      max_rel=0.000e+00
  case=extreme    max_rel=3.400e-16
  case=cancel     max_rel=3.879e-16
  case=nearconst  max_rel=3.879e-16
  case=tiny       max_rel=1.619e-19
  big skew       400k max_rel=5.099e-15
  big skew       1m max_rel=5.883e-15
  big extreme    400k max_rel=3.566e-14
  big tiny       400k max_rel=4.371e-18
  big nearconst  400k max_rel=5.615e-15
  big cancel     400k max_rel=5.615e-15
[2] custom six-shape streams
  equal-weight           max_rel=2.138e-16 cuts_ok
  weight-span-mixed-key  max_rel=1.538e-15 cuts_ok
  center-1e150           max_rel=2.047e-16 cuts_ok
  nearconst-value        max_rel=3.921e-16 cuts_ok
  cancel-mixed-sign-key  max_rel=3.310e-16 cuts_ok
  subnormal-scale        max_rel=8.095e-20 cuts_ok
  nearconst-u-step1e-12  max_rel=4.652e-14 cuts_ok
  constant-u-*           max_rel=0.000e+00 cuts_ok
  cnt-boundaries         max_rel=0.000e+00 cuts_ok
[3] differential vs embedded reference on malformed streams
  differential iterations completed: 240 (outcome/codes/split parity hard)
[4] concurrency
  8 threads x 4 rounds all bit-identical to single-thread
[5] result ownership
  retained arrays stable across subsequent calls

FUZZ ALL PASS
FUZZ_EXIT=0
```

说明：`[3]` 中仅有 3 条“我方 vs 内嵌只读参照”的宽阈值数值漂移提示（最大相对
~1.2e-7，出现在随机混合缺陷流上）；该参照是刻意的逐值自适应近似实现（其自适应
尺度在个别对抗性次正规多块上会把 spread 塌成 0），而验收的数值权威是
`check.expect_exact` 的 Fraction 高精度参照，`[1][2]` 已对全部形态硬校验 ≤1e-12。
错误结局/错误码/切分一致性对 240 组结构化畸形流与 60 组随机字节流全部 parity。
