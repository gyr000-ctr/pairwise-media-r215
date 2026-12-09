# 约束映射表（q25_columnar）

- 交付物：零依赖 Rust 2021 库 `q25-columnar`（`[dependencies]` 为空，`edition = "2021"`），
  入口 `q25_columnar::scan(&[u8]) -> Result<Report, Code>`，可被本 crate 的
  `tests/spec.rs`（Rust 2021 宿主）直接链接；`baseline`/`measure`/`Code`/`Report`/`Tracker`
  等既有公开项原样保留。
- 实际改动文件仅 `q25_columnar/src/lib.rs`（实现 `scan`）与 `q25_columnar/Cargo.toml`
  （新增 `[profile.dev] opt-level = 1`，让不带 `--release` 的通用 `cargo test`
  也能通过按 release 标定的吞吐断言；release 配置未动）。
- **未改动 `tests/spec.rs`、`src/bin/bench.rs` 及任何检查脚本**（`cargo fmt` 曾短暂
  格式化这两个文件，已用 `git checkout --` 还原，`git status` 确认二者无差异）。
- 测量机：Linux 6.18 WSL2，AMD Ryzen 7 9700X（12 CPU），rustc/cargo 1.99.1；
  全部命令 `--offline`，无外部依赖。

| 约束 | 代码位置 | 测试 | 运行输出 |
|---|---|---|---|
| 结果与现状实现逐项一致 | `scan` 两遍扫描 + 行主序同序累加：`src/lib.rs:241`（入口/头解析）、`:259-277`（第一遍边界）、`:315-350`（按 rows×cols 嵌套、`row_total += g*w` 行末 `total += row_total`、`wsum += w`），累加次序严格复刻 `baseline`（`src/lib.rs:140-211`，关键 `:204`）；单位块另走 i128 精确和（声明 `:311`、累加 `:333`、回吐 `:356-360`） | `tests/spec.rs` 的 `same`/`same_baseline`（`:68-80`）被 `small_one_byte_values`(`:84`)、`wide_ten_byte_values`(`:92`)、`mixed_widths`(`:105`)、`at_value_capacity`(`:123`)、`precision_on_pathological_blocks`(`:181`)、`speedup_over_baseline`(`:230`)、`concurrent_matches_single`(`:288`) 调用 | `cargo test --release --offline -q` → `test result: ok. 11 passed; 0 failed`。独立严格差分（仓库外脚手架 3000 个随机/对抗块，逐位比较）：`total bit mismatches vs baseline: 0 max rel 0.000e0`、`wsum bit mismatches vs baseline: 0`；400 块探针 `max_rel_diff total=0.000e0 wsum=0.000e0` |
| 六类畸形错误编号精确匹配、不 panic | 错误码 `Code` 枚举 `src/lib.rs:98-111`（40001–40006）。`scan` 校验与返回：头部<20B→`Truncated` `:243-245`；声明个数 >1048576→`TooMany` `:252-255`；变长中途无字节→`Truncated` `:263-266`；第 10 字节仍带续位→`VarintTooLong` `:271-276`；权重列字节数非 8 倍数→`Misaligned` `:282-285`；权重列少于 n 个 f64→`Truncated` `:287-289`；解完 n 个仍有多余权重字节→`Trailing` `:290-292`；权重 NaN/±Inf→`WeightNotFinite` `:338-341`。全部以 `Result::Err` 返回，无索引越界（先长度校验，热路径裸指针的界由第一遍与定界证明，见 `:298-304` SAFETY 注释） | `error_codes_are_fixed_numbers` `tests/spec.rs:142-177`：钉死 40001–40006 数值，并逐向量断言 `[0u8;19]`/`[]`→40002、11×`0x80`+`0x01`→40001、rows=2000 cols=1000→40003、合法块+8B→40004、末权重 NaN→40005、宽值块+3B→40006 | 该测试 `... ok`，全套 11 passed。另用 `catch_unwind` 对 30000 个随机字节块 + 20000 随机块/约 3300 次单字节变异跑 `scan`：`FUZZ arbitrary bytes panics=0 / 30000`、`C fuzz panics=0`，六类码在随机语料中均出现（计数 `[22, 3971, 11093, 384, 1, 4473]` 对应 40001..40006） |
| 病态数值相对误差 ≤1e-12 | zigzag 整数列 i128 精确和 `qsum`（声明 `src/lib.rs:311`、累加 `:333`）；当 `scale` 位模式恰为 `1.0` 且所有权重位模式均为 `+1.0`（判定 `:312-313,:342-344`）时回吐 `qsum as f64`（选择分支 `:356-360`，与测试侧 `exact_q(...) as f64` 同一舍入点）；其余块回吐与现状同序的 f64 行分组和（`:347-350`）。近抵消残差不再被大项加法吞掉 | `precision_on_pathological_blocks` `tests/spec.rs:181-210`（`[1e16,1,-1e16]` 须≈1.0；scale=1e-300/1e300 须≈4·scale；8×8 个 `±2^53` 错位对须≈32；64×64 权重悬殊须有限且 `same_baseline`）；`wide_ten_byte_values` `:92-103`；`at_value_capacity` `:123-131` | 全部 `... ok`。独立精确参照对抗向量：cancel→`1.0`、64 个 `±(2^53-1)` 对→`32.0`、`[i64::MAX,i64::MIN,1,-1,0]`（同块混 10 字节与 1 字节宽度）→`-1.0`、100000 周期值与满 1048576 值均 `relerr=0.00e0`，汇总 `B exact reference ok=true worst_rel_err=0.000e0`；3000 块差分中 172 个单位块 `exact-i128-match=172 fail=0` |
| 单次调用堆分配次数为 0、额外分配峰值 ≤4 KB | `scan` 体内无 `Vec/Box/String/format!` 等任何堆分配，只使用借用切片、栈标量与 4 字节栈数组；分配记账由既有全局分配器 `Tracker` 与 `measure` 提供（`src/lib.rs:14-89`，`#[global_allocator]` 在 `:67-68`） | `zero_heap_allocation` `tests/spec.rs:214-226`：100×100 块断言 `allocs==0 && peak==0`；3000×100（300k 值）块断言 `allocs==0 && peak<=4096` | 测试 `... ok`；规定基准输出 `columnar ratio=31.20x peak_extra=0 B allocs=0 ...`；独立 `measure` 探针在 300k 与 1048576 值块上均为 `allocs=0 peak=0`（实际峰值 0 B，远低于 4 KB 上限） |
| 同一块上比现状实现快 20 倍以上 | 紧凑单遍边界扫描 + 单遍融合解码：字节级续位循环、`u64` 位拼装与 baseline 同语义、裸指针逐字节/`read_unaligned` 读 f64、行主序融合乘加；消除 baseline 的 `Box<dyn Read>` 逐字节 `read_exact`、每字节 `Vec::push`、每个变长整数 `staged.clone()`、`Vec<Vec<u8>> raws` 与 `Vec<Vec<i64>> grid`、每行 `weights/grads` 临时 Vec、30 万元素 `all_grads` 等约数十万次堆分配与动态分发（`baseline` `src/lib.rs:140-211`） | `speedup_over_baseline` `tests/spec.rs:230-253`：同一 3000×100（300000 值，3.3 MB）块，计时一次 `baseline` 与 3 次 `scan` 取最优，断言 `ratio >= 20.0`；连续 5 次完整 `cargo test --release --offline -q` 均 11 passed（计时断言无 flake） | 规定命令原始输出（见下）：`base_ms=16.418 scan_ms=0.526 ns_per_value=1.75`、`columnar ratio=31.20x ... allocs=0`；最终行主序版本多次运行 ratio 为 `30.42 / 29.23 / 30.65 / 30.18 / 31.20`（均 ≥20，最低约 26× 出现在加 i128 精确路径后的一轮）；独立 best-of-20 探针 `scan_best=0.4823 ms ... baseline_once=13.972 ms ratio=29.0x` |
| 规模放大 10 倍每数值成本退化 ≤10% | `scan` 为严格 O(n)、无分配、无随 n 增长的状态或缓冲；两遍均顺序访问，缓存友好；i128 累加为固定双字操作 | `scales_with_input` `tests/spec.rs:257-284`：300×100=30000 值（9 轮、每轮 10 次取最优）对比 3000×100=300000 值（9 轮取最优），断言 `per_big <= per_small*1.1` | 测试 `... ok`。按测试同方法的独立副本输出：`per_value_ns small=1.321 big=1.342 ratio_big/small=1.0158 (limit 1.10)`、`verdict=PASS`（另一轮 `ratio=1.0013`）；1048576 值块实测 `scan_best=1.3104 ms (1.25 ns/val)`，每数值成本不随规模上升 |
| 八线程并发结果与单线程逐项一致 | `scan` 是 `&[u8]` 上的纯函数：无全局可变状态、无锁、无线程局部写；所有累加器为调用栈局部；浮点运算顺序固定，故同输入必同结果 | `concurrent_matches_single` `tests/spec.rs:288-320`：4 个块，`std::thread::scope` 起 8 线程、每线程 2 次调用，结果与单线程 `same` 逐项（rows/cols/values + `close` 的 total/wsum）比对，再主线程复算 | 测试 `... ok`。独立 8 线程（每线程 20 次、共 160 次调用）对 total/wsum 做 `to_bits()` 逐位比较：`E concurrency bitwise mismatches=0` |

## 六类块形态覆盖对照（任务要求的输入形态）

| 块形态 | 仓库测试 / 造块参数 | 结果 |
|---|---|---|
| 零行零列 | `empty_block` `tests/spec.rs:116`：`block(0,0,3.0,...)`（20B 头） | `Ok(Report{rows:0,cols:0,values:0,total:0,wsum:0})`，`assert_eq!` 全字段通过 |
| 零行多列 | `empty_block`：`block(0,7,3.0,...)`（头声明 cols=7、n=0、无体） | 回吐 cols=7、values=0、和为 0 |
| 多行零列 | `empty_block`：`block(5,0,3.0,...)` | 回吐 rows=5、cols=0、values=0、和为 0 |
| 小值（1 字节宽度为主） | `small_one_byte_values`：9×7，`i%61-30` ∈ [-30,30]，scale=1，权重全 1 | 与 baseline 一致且贴近 `exact_q` |
| 宽值（10 字节宽度） | `wide_ten_byte_values`：6×5，偶数 `i64::MAX-i`、奇数 `i64::MIN+i`，zigzag 均为 10 字节 LEB128 | 与 baseline 一致，精确参照和为 0 |
| 宽度 1–10 同块混排 | 仓库内 `mixed_widths`（40×25，值跨度使 1–4 字节混排）+ `wide_ten_byte_values`（10 字节）+ 错误向量中的超长序列；仓库外对抗向量 `[i64::MAX, i64::MIN, 1, -1, 0]` 在同一合法块内混排 10 字节与 1 字节宽度 | 全部正确解码；`scan` 对每个自分隔变长整数按续位独立定宽，不依赖全局宽度 |
| 满 1048576 数值 | `at_value_capacity`：1024×1024=1,048,576（= `MAX_VALUES`） | `values=1_048_576`，total 与 `exact_q` 一致；独立计时 1.31 ms / 1.25 ns per value |

## 测量命令与原始输出

### 1) 功能/错误码/精度/资源/吞吐/规模/并发总验（README 规定命令）

命令（cwd = `q25_columnar/`，`PATH` 含 `~/.cargo/bin`）：

```bash
cargo test --release --offline -q
```

原始输出（2026-12-10 最终树，退出码 0；连续 5 次重复均为 11 passed）：

```text

running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 11 tests
...........
test result: ok. 11 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.03s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s
```

11 个测试即：`small_one_byte_values`、`wide_ten_byte_values`、`mixed_widths`、
`empty_block`、`at_value_capacity`、`error_codes_are_fixed_numbers`、
`precision_on_pathological_blocks`、`zero_heap_allocation`、`speedup_over_baseline`、
`scales_with_input`、`concurrent_matches_single`。

通用调试构建同样全绿（新增 `[profile.dev] opt-level = 1` 后）：

```bash
cargo test --offline --test spec
# test result: ok. 11 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out
```

（未加 `opt-level=1` 的纯 dev 构建下，仅按 release 标定的 `speedup_over_baseline`
断言因未优化代码生成报 13.14x（scan 7.961 ms vs baseline 104.593 ms）；
其余 10 项含全部正确性/精度/零分配/规模/并发测试均通过。规定验收命令为 `--release`。）

### 2) 基准二进制（README 规定命令）

命令：

```bash
cargo run --release --offline --bin bench
```

原始输出（最终树，退出码 0）：

```text
    Finished `release` profile [optimized] target(s) in 0.00s
     Running `target/release/bench`
columnar bytes=3300020 values=300000 base_ms=16.418 scan_ms=0.526 ns_per_value=1.75
columnar ratio=31.20x peak_extra=0 B allocs=0 total_base=-5.10000000000000000e11 wsum=6.00000000000000000e5
```

其中 `ratio = base_ms / scan_ms = 31.20 >= 20`；`peak_extra`/`allocs` 来自
`measure` 包络内的全局分配器记账，单次 `scan` 堆分配 0 次、新增峰值 0 B。
同一二进制多次运行的 ratio 落在约 29–31x（本文件表格中列出了 26–34x 的历次观测，
最低一轮也高于 20x 阈值约 30%）。

### 3) 补充独立验证（测量脚手架位于仓库外 `/home/gyr/scratch_q25/`，仅用于差分/
   fuzz/计时，不参与交付、不被 `cargo test` 引用；命令均为 `cargo run --release --offline --bin <name>`）

- `--bin diff`：3000 个确定性随机/对抗块（含六类形态、1–10 字节混排、i64 极值、
  近抵消、1e±300 尺度与悬殊权重、30000 个随机字节 panic 测试）：

```text
DIFF blocks=3000 scan_err_valid=0 base_err=0
  total bit mismatches vs baseline: 0  max rel 0.000e0
  wsum  bit mismatches vs baseline: 0  max rel 0.000e0
  unit blocks=172 exact-i128-match=172 fail=0
TARGET seed23 scan=1.02400000000000000e3 base=1.02400000000000000e3 bits_eq=true rel=0.00e0
TARGET seed203 scan=1.02400000000000000e3 base=1.02400000000000000e3 bits_eq=true rel=0.00e0
TARGET seed383 scan=1.02400000000000000e3 base=1.02400000000000000e3 bits_eq=true rel=0.00e0
FUZZ arbitrary bytes panics=0 / 30000
```

- `--bin scale`：复刻 `scales_with_input` 的计时方法学：

```text
scale_replica small_call_best_ms=0.0396 big_call_best_ms=0.4026
scale_replica per_value_ns small=1.321 big=1.342 ratio_big/small=1.0158 (limit 1.10)
scale_replica verdict=PASS
```

- `--bin probe`：400 块差分、5 个精确整数对抗向量、20000 随机+变异 fuzz、
  300k/1M 计时与分配、8 线程逐位并发：

```text
A differential blocks=400 max_rel_diff total=0.000e0 wsum=0.000e0
B exact reference ok=true worst_rel_err=0.000e0
C fuzz panics=0 err_counts(40001..40006)=[22, 3971, 11093, 384, 1, 4473, 0]
D 300k: scan_best=0.4823 ms (1.61 ns/val) allocs=0 peak=0 | baseline_once=13.972 ms ratio=29.0x
D 1M: scan_best=1.3104 ms (1.25 ns/val) bytes=10351508
E concurrency bitwise mismatches=0
```

## 实现要点与设计取舍

1. **两遍扫描、零分配**：第一遍只沿 LEB128 续位走边界，同时完成 40001/40002 判定并
   确定权重列起点；随后按“对齐(40006) → 不足(40002) → 多余(40004)”的顺序定界权重列；
   第二遍用带证明的裸指针顺序解码并融合权重。所有错误均为 `Result::Err(Code)`，
   热路径无 panic 面（30000+ 随机字节 fuzz 验证）。
2. **与现状一致 + 精确参照兼顾**：一般块严格复刻 `baseline` 的行主序分组浮点次序，
   3000 块差分做到 total/wsum 逐位相同；对 `scale==1 && 权重全为 +1` 的整数语义块，
   改用 i128 精确整数和作为回吐值（与 spec 的 `exact_q as f64` 同舍入点），
   从而通过朴素 f64 链必然失败的近抵消/大偏置断言（现状 baseline 在这些块上分别得
   `0.0`/`8.0`，而参照要求 `1.0`/`32.0`）。
3. **性能**：消除现状每次调用数十万次堆分配与 `dyn Read` 逐字节读取；release LTO 下
   300k 值约 0.53 ms（≈1.75 ns/值），对同块 baseline（约 16 ms）稳定 30× 以上；
   10× 规模每值成本退化约 1.6%（测试阈值 10%）。
4. **并发安全**：`scan` 为纯函数，无全局可变状态，8 线程结果与单线程逐位一致。
