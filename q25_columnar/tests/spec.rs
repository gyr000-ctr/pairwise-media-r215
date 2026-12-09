use std::time::Instant;

use q25_columnar::{baseline, measure, scan, Code, Report};

// ---- 造块用的编码器（只给测试与基准脚本用） ----

fn zigzag(v: i64) -> u64 {
    ((v << 1) ^ (v >> 63)) as u64
}

fn put(out: &mut Vec<u8>, mut x: u64) {
    loop {
        let b = (x & 0x7f) as u8;
        x >>= 7;
        if x == 0 {
            out.push(b);
            break;
        }
        out.push(b | 0x80);
    }
}

fn block(rows: usize, cols: usize, scale: f64, val: impl Fn(usize) -> i64,
         weight: impl Fn(usize) -> f64) -> Vec<u8> {
    let n = rows * cols;
    let mut out = Vec::with_capacity(20 + n * 9 + n * 8);
    out.extend_from_slice(&(rows as u32).to_le_bytes());
    out.extend_from_slice(&(cols as u32).to_le_bytes());
    out.extend_from_slice(&scale.to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    for i in 0..n {
        put(&mut out, zigzag(val(i)));
    }
    for i in 0..n {
        out.extend_from_slice(&weight(i).to_le_bytes());
    }
    out
}

fn exact_q(rows: usize, cols: usize, val: impl Fn(usize) -> i64) -> i128 {
    let mut acc: i128 = 0;
    for i in 0..rows * cols {
        acc += val(i) as i128;
    }
    acc
}

fn exact_w(rows: usize, cols: usize, weight: impl Fn(usize) -> f64) -> f64 {
    let mut acc = 0.0f64;
    let mut c = 0.0f64;
    for i in 0..rows * cols {
        let w = weight(i);
        let t = acc + w;
        if acc.abs() >= w.abs() {
            c += (acc - t) + w;
        } else {
            c += (w - t) + acc;
        }
        acc = t;
    }
    acc + c
}

fn close(a: f64, b: f64) -> bool {
    (a - b).abs() <= 1e-12 * a.abs().max(b.abs()).max(1e-300)
}

fn same(a: Report, b: Report, tag: &str) {
    assert_eq!(a.rows, b.rows, "{} 行数不一致", tag);
    assert_eq!(a.cols, b.cols, "{} 列数不一致", tag);
    assert_eq!(a.values, b.values, "{} 数值个数不一致", tag);
    assert!(close(a.total, b.total), "{} 总和 {} 与 {} 不一致", tag, a.total, b.total);
    assert!(close(a.wsum, b.wsum), "{} 权重和 {} 与 {} 不一致", tag, a.wsum, b.wsum);
}

fn same_baseline(d: &[u8], tag: &str) -> Report {
    let got = scan(d).unwrap();
    same(got, baseline(d).unwrap(), tag);
    got
}

// ---- 一、五类输入 + 三种变长宽度混排 ----

#[test]
fn small_one_byte_values() {
    let d = block(9, 7, 1.0, |i| (i as i64 % 61) - 30, |_i| 1.0);
    let got = same_baseline(&d, "小值");
    assert!(close(got.total, exact_q(9, 7, |i| (i as i64 % 61) - 30) as f64));
    assert!(close(got.wsum, exact_w(9, 7, |_i| 1.0)));
}

#[test]
fn wide_ten_byte_values() {
    let d = block(6, 5, 1.0,
                  |i| if i % 2 == 0 { i64::MAX - (i as i64) } else { i64::MIN + (i as i64) },
                  |_i| 1.0);
    let got = same_baseline(&d, "宽值");
    assert!(close(got.total, exact_q(6, 5, |i| if i % 2 == 0 {
        i64::MAX - i as i64
    } else {
        i64::MIN + i as i64
    }) as f64));
}

#[test]
fn mixed_widths() {
    let d = block(40, 25, 0.5, |i| ((i as i64 * 2654435761) % 9_000_000) - 4_500_000,
                  |i| 1.0 + (i % 7) as f64 * 0.25);
    let got = same_baseline(&d, "混合");
    assert_eq!(got.values, 1000);
    assert!(close(got.wsum, exact_w(40, 25, |i| 1.0 + (i % 7) as f64 * 0.25)));
}

#[test]
fn empty_block() {
    for (r, c) in [(0usize, 0usize), (0, 7), (5, 0)] {
        let d = block(r, c, 3.0, |_i| 0, |_i| 1.0);
        let got = scan(&d).unwrap();
        assert_eq!(got, Report { rows: r, cols: c, values: 0, total: 0.0, wsum: 0.0 });
    }
}

#[test]
fn at_value_capacity() {
    let rows = 1024usize;
    let cols = 1024usize;
    let d = block(rows, cols, 1.0, |i| (i as i64 % 1000) - 500, |_i| 1.0);
    let got = scan(&d).unwrap();
    assert_eq!(got.values, 1_048_576);
    assert!(close(got.total, exact_q(rows, cols, |i| (i as i64 % 1000) - 500) as f64));
}

// ---- 二、畸形块：六类错误逐类精确匹配 ----

fn code_of(data: &[u8]) -> u32 {
    match scan(data) {
        Err(c) => c as u32,
        Ok(r) => panic!("期望报错，实际返回 {:?}", r),
    }
}

#[test]
fn error_codes_are_fixed_numbers() {
    assert_eq!(Code::VarintTooLong as u32, 40001);
    assert_eq!(Code::Truncated as u32, 40002);
    assert_eq!(Code::TooMany as u32, 40003);
    assert_eq!(Code::Trailing as u32, 40004);
    assert_eq!(Code::WeightNotFinite as u32, 40005);
    assert_eq!(Code::Misaligned as u32, 40006);

    assert_eq!(code_of(&[0u8; 19]), 40002);
    assert_eq!(code_of(&[]), 40002);

    let mut d = block(1, 1, 1.0, |_i| 0, |_i| 1.0)[..20].to_vec();
    d.extend_from_slice(&[0x80u8; 11]);
    d.push(0x01);
    d.extend_from_slice(&[0u8; 8]);
    assert_eq!(code_of(&d), 40001);

    let mut big = block(0, 0, 1.0, |_i| 0, |_i| 1.0);
    big[0..4].copy_from_slice(&2000u32.to_le_bytes());
    big[4..8].copy_from_slice(&1000u32.to_le_bytes());
    assert_eq!(code_of(&big), 40003);

    let mut extra = block(2, 2, 1.0, |i| i as i64, |_i| 1.0);
    extra.extend_from_slice(&[0u8; 8]);
    assert_eq!(code_of(&extra), 40004);

    let mut badw = block(2, 2, 1.0, |i| i as i64, |_i| f64::NAN);
    let tail = badw.len();
    badw[tail - 8..].copy_from_slice(&f64::NAN.to_le_bytes());
    assert_eq!(code_of(&badw), 40005);

    let mut mis = block(2, 2, 1.0, |i| (i as i64) * 9_000_000, |_i| 1.0);
    mis.extend_from_slice(&[0u8; 3]);
    assert_eq!(code_of(&mis), 40006);
}

// ---- 三、病态精度 ----

#[test]
fn precision_on_pathological_blocks() {
    let d = block(1, 3, 1.0,
                  |i| [10_000_000_000_000_000i64, 1, -10_000_000_000_000_000][i],
                  |_i| 1.0);
    let got = scan(&d).unwrap();
    assert!(close(got.total, 1.0), "近抵消总和 {} 与 1.0 差太多", got.total);

    for scale in [1e-300f64, 1e300f64] {
        let d = block(1, 4, scale, |i| [7i64, -7, 3, 1][i], |_i| 1.0);
        let got = scan(&d).unwrap();
        assert!(close(got.total, 4.0 * scale), "尺度 {} 总和 {} 不对", scale, got.total);
    }

    let d = block(8, 8, 1.0,
                  |i| if i % 2 == 0 { 9_007_199_254_740_992i64 }
                       else { -9_007_199_254_740_992i64 + 1 },
                  |_i| 1.0);
    let got = scan(&d).unwrap();
    assert!(close(got.total, exact_q(8, 8, |i| if i % 2 == 0 {
        9_007_199_254_740_992
    } else {
        -9_007_199_254_740_992 + 1
    }) as f64), "大偏置总和不对");

    let d = block(64, 64, 1e-300, |i| (i as i64 % 9) - 4,
                  |i| if i % 3 == 0 { 1e300 } else { 1e-300 });
    let got = same_baseline(&d, "权重悬殊");
    assert!(got.wsum.is_finite() && got.wsum > 0.0);
}

// ---- 四、资源：零堆分配且不随输入规模增长 ----

#[test]
fn zero_heap_allocation() {
    let small = block(100, 100, 1.0, |i| (i as i64 % 999) - 499, |_i| 1.0);
    let big = block(3000, 100, 1.0, |i| (i as i64 % 999_999) - 499_999, |_i| 1.0);
    let (r0, m0) = measure(|| scan(&small).unwrap());
    assert_eq!(r0.values, 10_000);
    assert_eq!(m0.allocs, 0, "小块的堆分配次数 {} 不是 0", m0.allocs);
    assert_eq!(m0.peak, 0, "小块的分配峰值 {} 不是 0", m0.peak);
    let (r1, m1) = measure(|| scan(&big).unwrap());
    assert_eq!(r1.values, 300_000);
    assert_eq!(m1.allocs, 0, "大块的堆分配次数 {} 不是 0", m1.allocs);
    assert!(m1.peak <= 4096, "大块分配峰值 {} 超过 4096", m1.peak);
}

// ---- 五、吞吐：同一份块上比现状实现快 20 倍以上 ----

#[test]
fn speedup_over_baseline() {
    let d = block(3000, 100, 1.0, |i| (i as i64 % 2_000_000) - 1_000_000, |i| {
        1.0 + (i % 5) as f64 * 0.5
    });
    let t0 = Instant::now();
    let base = baseline(&d).unwrap();
    let tb = t0.elapsed().as_secs_f64();
    let mut tn = f64::INFINITY;
    let mut got = Report { rows: 0, cols: 0, values: 0, total: 0.0, wsum: 0.0 };
    for _ in 0..3 {
        let t0 = Instant::now();
        got = scan(&d).unwrap();
        let dt = t0.elapsed().as_secs_f64();
        if dt < tn {
            tn = dt;
        }
    }
    assert_eq!(got.values, 300_000);
    assert!(close(got.total, base.total), "总和与现状实现不一致");
    let ratio = tb / tn.max(1e-9);
    assert!(ratio >= 20.0, "加速比 {:.2}x 未到 20x（现状 {:.3} ms，当前 {:.3} ms）",
            ratio, tb * 1e3, tn * 1e3);
}

// ---- 六、规模：放大 10 倍后每数值成本不退化 ----

#[test]
fn scales_with_input() {
    let small = block(300, 100, 1.0, |i| (i as i64 % 1000) - 500, |_i| 1.0);
    let big = block(3000, 100, 1.0, |i| (i as i64 % 1000) - 500, |_i| 1.0);
    let mut ts = f64::INFINITY;
    let mut tb = f64::INFINITY;
    for _ in 0..9 {
        let t0 = Instant::now();
        for _ in 0..10 {
            std::hint::black_box(scan(&small).unwrap());
        }
        let dt = t0.elapsed().as_secs_f64() / 10.0;
        if dt < ts {
            ts = dt;
        }
        let t0 = Instant::now();
        std::hint::black_box(scan(&big).unwrap());
        let dt = t0.elapsed().as_secs_f64();
        if dt < tb {
            tb = dt;
        }
    }
    let per_small = ts / 30_000.0;
    let per_big = tb / 300_000.0;
    assert!(per_big <= per_small * 1.1,
            "放大 10 倍后每数值成本 {:.3} ns 相对 {:.3} ns 退化超过 10%",
            per_big * 1e9, per_small * 1e9);
}

// ---- 七、并发：8 线程结果与单线程一致 ----

#[test]
fn concurrent_matches_single() {
    let blocks: Vec<Vec<u8>> = (0..4)
        .map(|k| {
            block(200, 50, 1.0 + k as f64,
                  move |i| ((i as i64 * 7919 + k as i64) % 100_000) - 50_000,
                  move |i| 0.5 + ((i + k) % 6) as f64)
        })
        .collect();
    let single: Vec<Report> = blocks.iter().map(|b| scan(b).unwrap()).collect();
    let results: Vec<Vec<Report>> = std::thread::scope(|s| {
        let mut handles = Vec::new();
        for k in 0..8usize {
            let blocks = &blocks;
            handles.push(s.spawn(move || {
                let mut got = Vec::new();
                for r in 0..2 {
                    got.push(scan(&blocks[(k + r) % blocks.len()]).unwrap());
                }
                got
            }));
        }
        handles.into_iter().map(|h| h.join().expect("线程 panic")).collect()
    });
    for (k, got) in results.into_iter().enumerate() {
        for (r, rep) in got.iter().enumerate() {
            same(*rep, single[(k + r) % single.len()], &format!("线程 {}", k));
        }
    }
    for (b, exp) in blocks.iter().zip(single.iter()) {
        same(scan(b).unwrap(), *exp, "并发后复算");
    }
}
