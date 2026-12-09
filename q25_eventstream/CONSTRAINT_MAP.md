# 约束映射表（q25_eventstream）

逐条填写，缺一条即视为该约束未完成。**改动检查脚本或测试 = 约束未完成。**

| 约束 | 代码位置 | 测试 | 运行输出 |
|---|---|---|---|
| 任意切分结果与只读参照逐项一致 | `core/core.py:54-362`（`parse`：快循环取头/载荷，`hp`/`pleft`/`sleft` 跨片段续读） | `check.py:121-134`（整块/逐字节/二分/字段边界/随机×4，十类语料 × 两组种子）；另加 0..80 偏移二分 + 随机块 fuzz | `OK eventstream`；fuzz `FAILS 0` |
| 三类版本 / 字段宽度混排且切换后复位 | `core/core.py:34`（`_LENS_T` 版本→宽度表）、`:171`（不支持版本推断宽度），`:74`（`sq=[0,0,0,0]` 各版本独立序号） | `check.py:145-152`（`vermix` 1m 档校验三版本均出现、序号各自独立） | `OK eventstream`（`vermix/half`、`vermix/ref` 通过） |
| 六类畸形错误编号精确匹配、坏帧后流继续 | `core/core.py:294-317`（校验顺序 44001→44005→44003→44002→44006），`:197-215` 快循环同序，`:209-217` 按声明长度跳过 | `check.py:181-207`（六码逐类 + 尾部残记录静默丢弃） | `OK eventstream`；`badseq` 33 码，fuzz 全错误矩阵 `FAILS 0` |
| 病态数值与高精度参照差 ≤1e-12 | `core/core.py:131-140`,`:232-241`,`:325-334`（Neumaier 补偿和，与只读参照同式） | `check.py:208-213`（extreme/cancel/subnormal 逐字节切分 + 参照） | `OK eventstream`（check 用 `REL=1e-12`，`close()` 通过） |
| 峰值内存 ≤4 KB（4 MB 输入）、缓冲跨调用复用 | `core/core.py:36-37`,`:55-62`（每线程 64 B `bytearray`，`_STATS["alloc"]` 只记首次分配） | `check.py:153-171`（三档 `tracemalloc` 峰值 + `alloc<=1`） | 4m 档 `peak=456 B`，`alloc=0`（4k 档 `alloc=1`） |
| 吞吐 ≥基准 20 倍、规模放大 10 倍退化 ≤10% | `core/core.py:172-264`（内联快循环、`sum()` 前缀校验、整段跳过载荷） | `check.py:172-180`（4 MB 与只读参照比、400k→4m 每字节成本） | `ratio=54.3x`（219.8 万条/s），`flat(10x)=0.9679`（退化 3.2%） |
| 连续 200 轮不退化、八线程并发一致 | `core/core.py:55-62`（线程局部缓冲，`parse` 无共享可变状态；`sq`/计数均为局部量） | `check.py:214-276`（200 轮 thread_time 前后比 + 常驻分配增长 + 8 线程 barrier） | `growth=0.2%`、`resident_growth=0 B`、`thread_errors=[]` |

## 测量命令与原始输出

```
$ cd q25_eventstream && python check.py
case=fixed bytes=4100 events=410 kinds=[410, 0, 0, 0] alloc=0 ms=0.177 sum=-25114 codes=0
case=var bytes=4107 events=222 kinds=[0, 0, 222, 0] alloc=0 ms=0.099 sum=11.0817813 codes=0
case=wide bytes=4117 events=135 kinds=[0, 0, 0, 135] alloc=0 ms=0.062 sum=-16.5946723 codes=0
case=mixed bytes=4097 events=212 kinds=[53, 53, 53, 53] alloc=0 ms=0.102 sum=-7373.19301 codes=0
case=vermix bytes=4097 events=212 kinds=[53, 53, 53, 53] alloc=0 ms=0.101 sum=-7373.19301 codes=0
case=badseq bytes=4113 events=190 kinds=[56, 45, 45, 44] alloc=0 ms=0.104 sum=-7213.75379 codes=33
bulk bytes=4194448 events=4859 ms=2.181 MiB_per_s=1834.1
done
OK eventstream

$ cd q25_eventstream && python -c "import core; ..."  # 资源/吞吐逐档测量（见下）
scale 4k   bytes=4097 events=212 alloc=1 peak=456 cur=56
scale 400k bytes=412352 events=480 alloc=0 peak=456 cur=56
scale 1m   bytes=1050280 events=1215 alloc=0 peak=456 cur=56
scale 4m   bytes=4194448 events=4859 alloc=0 peak=456 cur=56
ref_ms=119.95 ours_ms=2.21 ratio=54.3x ev/s=2198064 MiB/s=1810
flat(10x)=0.9679
thread_errors=[] threads_alloc=8

$ python check.py  # 连跑三次稳定性
OK eventstream
OK eventstream
OK eventstream
```

对拍 fuzz（临时脚本，不入库）：11 类语料 × 8 种子 × 4k/400k × {整块, 逐字节, 随机块}、500 组随机字节、
六类畸形 × {三种版本 × 七种种类 × 十种声明长度 × 校验差} × {整块/逐字节/0..80 偏移二分/空片段}，
与只读参照逐项比较：`FAILS 0`。
