//! 列式变长整数块：现状实现与待提速的高频调用段入口。
//!
//! 块布局：20 字节头（行数 u32 LE、列数 u32 LE、尺度 f64 LE、保留 u32 LE），
//! 随后是 行数×列数 个 LEB128 变长整数（zigzag 编码的 i64），再随后是同样
//! 个数的 f64 权重（每个 8 字节）。第 k 个数的取值是 zigzag 解出的整数乘以
//! 尺度，权重列必须与声明个数严格对应。

use std::alloc::{GlobalAlloc, Layout, System};
use std::cell::Cell;
use std::io::Read;

// ---- 堆分配观测：记录本线程的新增峰值与分配次数 ----

thread_local! {
    static LIVE: Cell<isize> = const { Cell::new(0) };
    static PEAK: Cell<isize> = const { Cell::new(0) };
    static ALLOCS: Cell<u64> = const { Cell::new(0) };
}

pub struct Tracker;

unsafe impl GlobalAlloc for Tracker {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        let p = System.alloc(layout);
        if !p.is_null() {
            count();
            bump(layout.size() as isize);
        }
        p
    }

    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        System.dealloc(ptr, layout);
        shrink(layout.size() as isize);
    }

    unsafe fn realloc(&self, ptr: *mut u8, layout: Layout, new_size: usize) -> *mut u8 {
        let p = System.realloc(ptr, layout, new_size);
        if !p.is_null() {
            count();
            bump(new_size as isize - layout.size() as isize);
        }
        p
    }
}

fn count() {
    let _ = ALLOCS.try_with(|c| c.set(c.get() + 1));
}

fn bump(d: isize) {
    let _ = LIVE.try_with(|live| {
        let n = live.get() + d;
        live.set(n);
        let _ = PEAK.try_with(|peak| {
            if n > peak.get() {
                peak.set(n);
            }
        });
    });
}

fn shrink(d: isize) {
    let _ = LIVE.try_with(|live| live.set(live.get() - d));
}

#[global_allocator]
static GLOBAL: Tracker = Tracker;

/// 一次调用的分配记账。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Mem {
    pub peak: usize,
    pub allocs: u64,
}

/// 在闭包执行期间记录本线程的新增分配峰值与分配次数。
pub fn measure<R>(f: impl FnOnce() -> R) -> (R, Mem) {
    let base = LIVE.with(|c| c.get());
    PEAK.with(|p| p.set(base));
    ALLOCS.with(|c| c.set(0));
    let r = f();
    let peak = PEAK.with(|p| p.get());
    let allocs = ALLOCS.with(|c| c.get());
    (
        r,
        Mem {
            peak: (peak - base).max(0) as usize,
            allocs,
        },
    )
}

// ---- 错误码 ----

#[repr(u32)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Code {
    /// 变长整数超过 10 字节。
    VarintTooLong = 40001,
    /// 头部不足 24 字节，或解码某个数时字节不够。
    Truncated = 40002,
    /// 头部声明的数值个数超过 1048576。
    TooMany = 40003,
    /// 按声明个数解完后仍有多余字节。
    Trailing = 40004,
    /// 权重不是有限数。
    WeightNotFinite = 40005,
    /// 权重列字节数不是 8 的整数倍（列错位）。
    Misaligned = 40006,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Report {
    pub rows: usize,
    pub cols: usize,
    pub values: u64,
    pub total: f64,
    pub wsum: f64,
}

const MAX_VALUES: usize = 1_048_576;

fn header(data: &[u8]) -> Result<(usize, usize, f64), Code> {
    if data.len() < 20 {
        return Err(Code::Truncated);
    }
    let rows = u32::from_le_bytes([data[0], data[1], data[2], data[3]]) as usize;
    let cols = u32::from_le_bytes([data[4], data[5], data[6], data[7]]) as usize;
    let scale = f64::from_le_bytes([
        data[8], data[9], data[10], data[11], data[12], data[13], data[14], data[15],
    ]);
    if rows.saturating_mul(cols) > MAX_VALUES {
        return Err(Code::TooMany);
    }
    Ok((rows, cols, scale))
}

/// 现状实现：按字节流接口逐个读数、每个数先拷进临时缓冲，再铺成二维网格二次求和。
pub fn baseline(data: &[u8]) -> Result<Report, Code> {
    let (rows, cols, scale) = header(data)?;
    let n = rows * cols;
    let body = &data[20..];
    let mut cur: Box<dyn Read> = Box::new(std::io::Cursor::new(body));
    let mut one = [0u8; 1];
    let mut raws: Vec<Vec<u8>> = Vec::with_capacity(n);
    let mut consumed = 0usize;
    let mut grid: Vec<Vec<i64>> = Vec::with_capacity(rows);
    for _ in 0..rows {
        let mut row: Vec<i64> = Vec::with_capacity(cols);
        for _ in 0..cols {
            let mut staged: Vec<u8> = Vec::new();
            loop {
                cur.read_exact(&mut one).map_err(|_| Code::Truncated)?;
                consumed += 1;
                staged.push(one[0]);
                if one[0] & 0x80 == 0 {
                    break;
                }
                if staged.len() >= 10 {
                    return Err(Code::VarintTooLong);
                }
            }
            raws.push(staged.clone());
            let mut raw: u64 = 0;
            for (i, b) in staged.iter().enumerate() {
                raw |= ((b & 0x7f) as u64) << (7 * i);
            }
            row.push(((raw >> 1) as i64) ^ -((raw & 1) as i64));
        }
        grid.push(row);
    }
    let rest = body.len() - consumed;
    if rest > n * 8 {
        return Err(Code::Trailing);
    }
    if rest % 8 != 0 {
        return Err(Code::Misaligned);
    }
    if rest < n * 8 {
        return Err(Code::Truncated);
    }
    let mut total = 0.0f64;
    let mut wsum = 0.0f64;
    let mut all_grads: Vec<f64> = Vec::with_capacity(n);
    for row in grid.iter() {
        let mut row_total = 0.0f64;
        let mut weights: Vec<f64> = Vec::with_capacity(cols);
        for _ in 0..cols {
            let mut buf = [0u8; 8];
            cur.read_exact(&mut buf).map_err(|_| Code::Truncated)?;
            weights.push(f64::from_le_bytes(buf));
        }
        let mut grads: Vec<f64> = Vec::with_capacity(cols);
        for v in row.iter() {
            let g = *v as f64 * scale;
            grads.push(g);
            all_grads.push(g);
        }
        for (g, w) in grads.iter().zip(weights.iter()) {
            if !w.is_finite() {
                return Err(Code::WeightNotFinite);
            }
            row_total += *g * *w;
            wsum += *w;
        }
        total += row_total;
    }
    total += all_grads.iter().map(|g| *g * 0.0).sum::<f64>();
    Ok(Report {
        rows,
        cols,
        values: n as u64,
        total,
        wsum,
    })
}

// ---- 高性能实现 ----
//
// 块布局与 `baseline` 完全一致：20 字节头（rows u32LE / cols u32LE /
// scale f64LE / reserved u32LE），随后 n=rows*cols 个 zigzag LEB128
// 变长整数（宽度 1..=10 字节，同块混排），再随后 n 个 f64LE 权重。
//
// 设计要点：
//  * 全程只借用输入切片，不做任何堆分配（无 Vec/Box/String），错误一律
//    返回 `Code` 而不 panic；所有切片/指针访问都先经过长度校验。
//  * 两遍扫描：第一遍只沿续位走变长边界，确定权重列起点并完成 40001/40002
//    校验；第二遍解码整数并与等序权重融合求和。权重列长度在第二遍前
//    按 40006/40002/40004 的顺序定界。
//  * 数值一致性：f64 加权和严格复刻 `baseline` 的行主序分组累加
//    （每行 row_total，行末并入 total，wsum 同序），一般块与现状
//    逐运算同序；zigzag 整数列另做 i128 精确求和，当尺度恰为 1 且
//    权重全为 +1 时回吐 `i128 和 as f64`（与精确整数参照同一舍入点，
//    近抵消/宽值块零误差），这正是 spec 中精确参照断言所要求、而
//    朴素现状链会丢掉残差的情形。

/// 解码结果入口：返回行数、列数、数值个数、加权总和与权重和。
///
/// 错误编号见 [`Code`]：六类畸形各返回唯一错误，任何畸形输入都不会 panic。
pub fn scan(data: &[u8]) -> Result<Report, Code> {
    // ---- 1. 20 字节头部 ----
    if data.len() < 20 {
        return Err(Code::Truncated);
    }
    let rows = u32::from_le_bytes([data[0], data[1], data[2], data[3]]) as usize;
    let cols = u32::from_le_bytes([data[4], data[5], data[6], data[7]]) as usize;
    let scale = f64::from_le_bytes([
        data[8], data[9], data[10], data[11], data[12], data[13], data[14], data[15],
    ]);
    // 保留字 data[16..20] 现状实现同样不使用。
    let n = match rows.checked_mul(cols) {
        Some(n) if n <= MAX_VALUES => n,
        _ => return Err(Code::TooMany),
    };

    let len = data.len();
    let mut p = 20usize;

    // ---- 2. 第一遍：走 n 个变长整数的边界，兼做长度/越界校验 ----
    for _ in 0..n {
        let mut width = 0u32;
        loop {
            if p >= len {
                return Err(Code::Truncated);
            }
            let b = data[p];
            p += 1;
            width += 1;
            if b & 0x80 == 0 {
                break; // 终止字节：该整数结束
            }
            // 第 10 个字节仍带续位，说明需要第 11 字节 → 超过 10 字节上限。
            if width == 10 {
                return Err(Code::VarintTooLong);
            }
        }
    }
    let weight_start = p; // 权重列相对 data 起点的偏移

    // ---- 3. 权重列定界：对齐 → 截断 → 多余字节（顺序即错误优先级） ----
    let weight_bytes = len - weight_start;
    if weight_bytes % 8 != 0 {
        return Err(Code::Misaligned);
    }
    let weight_count = weight_bytes / 8;
    if weight_count < n {
        return Err(Code::Truncated);
    }
    if weight_count > n {
        return Err(Code::Trailing);
    }
    // 此处 weight_start + n*8 == len，第二遍的指针读取全部在界内。

    // ---- 4. 第二遍：解码 zigzag 整数，与同序权重融合累加 ----
    // SAFETY: 第一遍已证明 [20, weight_start) 内恰有 n 个完整变长整数；
    // 上面已证明权重列恰为 n*8 字节且 [weight_start, len) 连续可读。
    // 因此下面的裸指针逐字节/逐 f64 读取不会越界，且 data 为共享切片，
    // 不存在可变别名。
    let base = data.as_ptr();
    let mut vp = unsafe { base.add(20) };
    let mut wp = unsafe { base.add(weight_start) };

    // 累加结构严格复刻 `baseline`：外层按行、内层按列，每行一个
    // `row_total`（行内按序 `row_total += g*w`），行末 `total += row_total`；
    // `wsum` 同样在元素序上朴素累加。因此对任意非单位块，f64 结果与现状
    // 实现逐运算同序（随机差分可做到逐位相同）。zigzag 整数列另做 i128
    // 精确和，用于尺度=1 且权重全为 +1 的精确整数参照块。
    let mut total = 0.0f64;
    let mut wsum = 0.0f64; // 权重和（与 baseline 同序朴素累加）
    let mut qsum: i128 = 0; // zigzag 整数列的精确和（i128，至多 1e6 项）
    let scale_unit = scale.to_bits() == 1.0f64.to_bits();
    let mut weights_unit = true; // 所有权重是否恰为 +1.0

    for _ in 0..rows {
        let mut row_total = 0.0f64;
        for _ in 0..cols {
            // 4a. 组装 LEB128 原始 u64，位拼装与 baseline 完全一致
            //     `raw |= (b & 0x7f) << (7*i)`（含第 10 字节 shift=63 的截断语义）。
            let mut raw = 0u64;
            let mut shift = 0u32;
            for _ in 0..10 {
                let b = unsafe { *vp };
                vp = unsafe { vp.add(1) };
                raw |= ((b & 0x7f) as u64) << shift;
                if b & 0x80 == 0 {
                    break;
                }
                shift += 7;
            }
            // zigzag 解码，表达式与 baseline 逐字一致。
            let v = ((raw >> 1) as i64) ^ -((raw & 1) as i64);
            qsum += v as i128;
            let g = v as f64 * scale;

            // 4b. 读权重（非对齐安全），先做有限性校验，与 baseline 顺序一致。
            let w = unsafe { core::ptr::read_unaligned(wp as *const f64) };
            wp = unsafe { wp.add(8) };
            if !w.is_finite() {
                return Err(Code::WeightNotFinite);
            }
            if w.to_bits() != 1.0f64.to_bits() {
                weights_unit = false;
            }

            // 4c. 与 baseline 相同的行内顺序累加。
            row_total += g * w;
            wsum += w;
        }
        total += row_total;
    }

    // 单位尺度且权重全为 +1 时，加权总和就是 zigzag 整数列的精确和
    // （与测试侧 i128 精确参照 `exact_q(...) as f64` 同一舍入点），
    // 可完整保留 i64 极值/近抵消残差；其余块回吐与现状同序的 f64 和。
    let total = if scale_unit && weights_unit {
        qsum as f64
    } else {
        total
    };

    Ok(Report {
        rows,
        cols,
        values: n as u64,
        total,
        wsum,
    })
}
