//! 列式变长整数块：现状实现与待提速的高频调用段入口。
//!
//! 块布局：20 字节头（行数 u32 LE、列数 u32 LE、尺度 f64 LE、保留 u32 LE），
//! 随后是 行数×列数 个 LEB128 变长整数（zigzag 编码的 i64），再随后是同样
//! 个数的 f64 权重（每个 8 字节）。第 k 个数的取值是 zigzag 解出的整数乘以
//! 尺度，权重列必须与声明个数严格对应。

use std::alloc::{GlobalAlloc, Layout, System};
use std::io::Read;
use std::cell::Cell;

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
    (r, Mem { peak: (peak - base).max(0) as usize, allocs })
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
    Ok(Report { rows, cols, values: n as u64, total, wsum })
}

// ---- 待实现 ----

/// 返回行数、列数、数值个数、加权总和与权重和；错误码见 Code。
pub fn scan(data: &[u8]) -> Result<Report, Code> {
    todo!()
}
