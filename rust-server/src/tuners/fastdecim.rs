// SPDX-License-Identifier: GPL-3.0-or-later
//! High sample-rate polyphase decimator shared by the Fobos, HackRF and
//! rtl_tcp DSP paths (port of Python `_decimate_iq` fast path).
//!
//! Each stage is equivalent to the original matrix formulation
//!
//!   out[j] = sum_{lag=0..=tpp} sum_{q=0..factor} x[off + q] * coeffs[lag*factor + q]
//!
//! which reduces to a standard complex FIR on the contiguous stream
//! `buf = tail ++ x`:
//!
//!   out[j] = sum_{k=0..length-1} hc[length-1-k] * buf[base_j + 1 + k]
//!
//! with `length = factor * tpp` and `base_j = rel + j * factor`.  Evaluating
//! this directly (instead of walking the `(tpp+1) * factor` matrix with a
//! branch per sample) lets every output use a branch-free, bounds-check-free
//! dot product over a slice of the input block, with an AVX2+FMA kernel
//! (runtime dispatched) for the hot loop.  Accumulation is float32 like the
//! Python native kernel (`sdr_polyphase_decim_cf32`).
use num_complex::Complex32;
use rustfft::{Fft, FftPlanner};
use std::collections::HashMap;
use std::f64::consts::PI;
use std::sync::{Arc, Mutex, OnceLock};

/// Cached forward FFT plan for the panorama bin count (avoids re-planning on
/// every spectrum frame).
pub(crate) fn cached_fft_plan(n: usize) -> Arc<dyn Fft<f32>> {
    static PLANS: OnceLock<Mutex<HashMap<usize, Arc<dyn Fft<f32>>>>> = OnceLock::new();
    let plans = PLANS.get_or_init(|| Mutex::new(HashMap::new()));
    if let Some(plan) = plans.lock().unwrap_or_else(|e| e.into_inner()).get(&n) {
        return plan.clone();
    }
    let mut planner = FftPlanner::<f32>::new();
    let plan = planner.plan_fft_forward(n);
    plans
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .insert(n, plan.clone());
    plan
}

/// Cached Hann window (periodic symmetric, n-1 denominator) for Welch PSDs.
pub(crate) fn cached_hanning(n: usize) -> Arc<Vec<f64>> {
    static WINDOWS: OnceLock<Mutex<HashMap<usize, Arc<Vec<f64>>>>> = OnceLock::new();
    let windows = WINDOWS.get_or_init(|| Mutex::new(HashMap::new()));
    if let Some(w) = windows.lock().unwrap_or_else(|e| e.into_inner()).get(&n) {
        return w.clone();
    }
    let w: Vec<f64> = if n <= 1 {
        vec![1.0; n]
    } else {
        (0..n)
            .map(|k| 0.5 - 0.5 * (2.0 * PI * k as f64 / (n as f64 - 1.0)).cos())
            .collect()
    };
    let w = Arc::new(w);
    windows
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .insert(n, w.clone());
    w
}

const FAST_DECIM_STOP_DB: f64 = 70.0;

fn kaiser(n: usize, beta: f64) -> Vec<f64> {
    fn i0(x: f64) -> f64 {
        let mut sum = 1.0;
        let mut term = 1.0;
        for k in 1..60 {
            term *= (x / (2.0 * k as f64)).powi(2);
            sum += term;
            if term < 1e-16 * sum {
                break;
            }
        }
        sum
    }
    if n <= 1 {
        return vec![1.0; n];
    }
    let denom = i0(beta);
    (0..n)
        .map(|k| {
            let x = 2.0 * k as f64 / (n as f64 - 1.0) - 1.0;
            i0(beta * (1.0 - x * x).max(0.0).sqrt()) / denom
        })
        .collect()
}

fn sinc(x: f64) -> f64 {
    if x.abs() < 1e-12 {
        1.0
    } else {
        (PI * x).sin() / (PI * x)
    }
}

pub(crate) fn fast_stage_tpp(sr_in: f64, factor: usize, fc: f64) -> Option<usize> {
    let sr_out = sr_in / factor as f64;
    if sr_out <= 2.0 * fc * 1.001 {
        return None;
    }
    let df_norm = (1.0 - 2.0 * fc / sr_out) / factor as f64;
    let est = (FAST_DECIM_STOP_DB - 8.0) / (2.285 * 2.0 * PI * df_norm) + 1.0;
    Some(1.max((est / factor as f64).ceil() as usize))
}

pub(crate) fn design_fast_stage(sr_in: f64, factor: usize, fc: f64) -> (Vec<f32>, usize) {
    let tpp = fast_stage_tpp(sr_in, factor, fc).unwrap_or(1);
    let length = factor * tpp;
    let sr_out = sr_in / factor as f64;
    let beta = 0.1102 * (FAST_DECIM_STOP_DB - 8.7);
    let w = kaiser(length, beta);
    let cutoff = sr_out / 2.0;
    let mut h: Vec<f64> = (0..length)
        .map(|i| {
            2.0 * cutoff / sr_in
                * sinc(2.0 * cutoff / sr_in * (i as f64 - (length as f64 - 1.0) / 2.0))
                * w[i]
        })
        .collect();
    let sum: f64 = h.iter().sum();
    let sum = if sum.abs() < 1e-12 { 1e-12 } else { sum };
    for v in h.iter_mut() {
        *v /= sum;
    }
    (h.iter().map(|v| *v as f32).collect(), tpp)
}

pub(crate) fn split_fast_decim(sr: f64, ratio: usize, fc: f64) -> Vec<(usize, Vec<f32>, usize)> {
    let mut best: Option<(f64, usize, usize)> = None;
    for a1 in 1..=ratio {
        if ratio % a1 != 0 {
            continue;
        }
        let a2 = ratio / a1;
        let Some(t1) = fast_stage_tpp(sr, a1, fc) else {
            continue;
        };
        let total = if a2 == 1 {
            t1 as f64
        } else {
            let Some(t2) = fast_stage_tpp(sr / a1 as f64, a2, fc) else {
                continue;
            };
            t1 as f64 + t2 as f64 / a1 as f64
        };
        if best.map(|b| total < b.0).unwrap_or(true) {
            best = Some((total, a1, a2));
        }
    }
    let (a1, a2) = best.map(|b| (b.1, b.2)).unwrap_or((ratio, 1));
    let (h1, tpp1) = design_fast_stage(sr, a1, fc);
    let mut stages = vec![(a1, h1, tpp1)];
    if a2 > 1 {
        let (h2, tpp2) = design_fast_stage(sr / a1 as f64, a2, fc);
        stages.push((a2, h2, tpp2));
    }
    stages
}

/// Complex dot product x[0..n] . taps[0..n], float32 accumulation.
#[inline]
pub(crate) fn complex_fir_dot(x: &[Complex32], taps: &[Complex32]) -> Complex32 {
    let n = x.len().min(taps.len());
    #[cfg(target_arch = "x86_64")]
    {
        if n >= 8
            && std::arch::is_x86_feature_detected!("avx2")
            && std::arch::is_x86_feature_detected!("fma")
        {
            // SAFETY: feature detection just confirmed AVX2 + FMA.
            return unsafe { complex_fir_dot_avx2(x, taps, n) };
        }
    }
    complex_fir_dot_scalar(x, taps, n)
}

#[inline]
fn complex_fir_dot_scalar(x: &[Complex32], taps: &[Complex32], n: usize) -> Complex32 {
    let mut re0 = 0.0f32;
    let mut im0 = 0.0f32;
    let mut re1 = 0.0f32;
    let mut im1 = 0.0f32;
    let mut k = 0usize;
    let xs = &x[..n];
    let ts = &taps[..n];
    while k + 2 <= n {
        let a = xs[k];
        let b = xs[k + 1];
        let ca = ts[k];
        let cb = ts[k + 1];
        re0 += a.re * ca.re - a.im * ca.im;
        im0 += a.re * ca.im + a.im * ca.re;
        re1 += b.re * cb.re - b.im * cb.im;
        im1 += b.re * cb.im + b.im * cb.re;
        k += 2;
    }
    if k < n {
        let a = xs[k];
        let ca = ts[k];
        re0 += a.re * ca.re - a.im * ca.im;
        im0 += a.re * ca.im + a.im * ca.re;
    }
    Complex32::new(re0 + re1, im0 + im1)
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2,fma")]
unsafe fn complex_fir_dot_avx2(x: &[Complex32], taps: &[Complex32], n: usize) -> Complex32 {
    use std::arch::x86_64::*;
    let xp = x.as_ptr() as *const f32;
    let cp = taps.as_ptr() as *const f32;
    let mut acc0 = _mm256_setzero_ps();
    let mut acc1 = _mm256_setzero_ps();
    let mut k = 0usize;
    while k + 8 <= n {
        let vx0 = _mm256_loadu_ps(xp.add(2 * k));
        let vc0 = _mm256_loadu_ps(cp.add(2 * k));
        let xr0 = _mm256_moveldup_ps(vx0);
        let xi0 = _mm256_movehdup_ps(vx0);
        let cs0 = _mm256_permute_ps(vc0, 0xB1);
        let p0 = _mm256_fmaddsub_ps(xr0, vc0, _mm256_mul_ps(xi0, cs0));
        acc0 = _mm256_add_ps(acc0, p0);

        let vx1 = _mm256_loadu_ps(xp.add(2 * k + 8));
        let vc1 = _mm256_loadu_ps(cp.add(2 * k + 8));
        let xr1 = _mm256_moveldup_ps(vx1);
        let xi1 = _mm256_movehdup_ps(vx1);
        let cs1 = _mm256_permute_ps(vc1, 0xB1);
        let p1 = _mm256_fmaddsub_ps(xr1, vc1, _mm256_mul_ps(xi1, cs1));
        acc1 = _mm256_add_ps(acc1, p1);
        k += 8;
    }
    while k + 4 <= n {
        let vx = _mm256_loadu_ps(xp.add(2 * k));
        let vc = _mm256_loadu_ps(cp.add(2 * k));
        let xr = _mm256_moveldup_ps(vx);
        let xi = _mm256_movehdup_ps(vx);
        let cs = _mm256_permute_ps(vc, 0xB1);
        let p = _mm256_fmaddsub_ps(xr, vc, _mm256_mul_ps(xi, cs));
        acc0 = _mm256_add_ps(acc0, p);
        k += 4;
    }
    let acc = _mm256_add_ps(acc0, acc1);
    let mut lanes = [0.0f32; 8];
    _mm256_storeu_ps(lanes.as_mut_ptr(), acc);
    let mut re = lanes[0] + lanes[2] + lanes[4] + lanes[6];
    let mut im = lanes[1] + lanes[3] + lanes[5] + lanes[7];
    while k < n {
        let a = *x.get_unchecked(k);
        let c = *taps.get_unchecked(k);
        re += a.re * c.re - a.im * c.im;
        im += a.re * c.im + a.im * c.re;
        k += 1;
    }
    Complex32::new(re, im)
}

/// Mean power (|x|^2) of a complex block, AVX2+FMA when available.
pub(crate) fn mean_power(iq: &[Complex32]) -> f64 {
    let n = iq.len();
    if n == 0 {
        return 0.0;
    }
    #[cfg(target_arch = "x86_64")]
    {
        if n >= 8
            && std::arch::is_x86_feature_detected!("avx2")
            && std::arch::is_x86_feature_detected!("fma")
        {
            let sum = unsafe { mean_power_sum_avx2(iq) };
            return sum / n as f64;
        }
    }
    let mut sum = 0.0f64;
    for c in iq {
        sum += (c.re as f64) * (c.re as f64) + (c.im as f64) * (c.im as f64);
    }
    sum / n as f64
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2,fma")]
unsafe fn mean_power_sum_avx2(iq: &[Complex32]) -> f64 {
    use std::arch::x86_64::*;
    let n = iq.len();
    let p = iq.as_ptr() as *const f32;
    let mut acc = _mm256_setzero_ps();
    let mut total = 0.0f64;
    let mut k = 0usize;
    while k + 4 <= n {
        let v = _mm256_loadu_ps(p.add(2 * k));
        acc = _mm256_fmadd_ps(v, v, acc);
        k += 4;
        if (k & 4095) == 0 {
            let mut lanes = [0.0f32; 8];
            _mm256_storeu_ps(lanes.as_mut_ptr(), acc);
            total += (lanes[0] + lanes[1] + lanes[2] + lanes[3]
                + lanes[4] + lanes[5] + lanes[6] + lanes[7]) as f64;
            acc = _mm256_setzero_ps();
        }
    }
    let mut lanes = [0.0f32; 8];
    _mm256_storeu_ps(lanes.as_mut_ptr(), acc);
    total += (lanes[0] + lanes[1] + lanes[2] + lanes[3]
        + lanes[4] + lanes[5] + lanes[6] + lanes[7]) as f64;
    while k < n {
        let c = *iq.get_unchecked(k);
        total += (c.re as f64) * (c.re as f64) + (c.im as f64) * (c.im as f64);
        k += 1;
    }
    total
}

/// Streaming complex FIR with real taps, "valid" mode (port of the Python
/// `sdr_fir_cf32` kernel).  `taps_rev` is the reversed tap table.
pub(crate) fn fir_complex_real_valid(
    tail: &mut Vec<Complex32>,
    taps_rev: &[f32],
    input: &[Complex32],
) -> Vec<Complex32> {
    let order = taps_rev.len();
    if input.is_empty() || order == 0 {
        return Vec::new();
    }
    let tail_len = order - 1;
    let mut buf: Vec<Complex32> = Vec::with_capacity(tail_len + input.len());
    if tail.len() == tail_len {
        buf.extend_from_slice(tail);
    } else {
        buf.resize(tail_len, Complex32::new(0.0, 0.0));
    }
    buf.extend_from_slice(input);
    let out_len = input.len();
    let mut out: Vec<Complex32> = vec![Complex32::new(0.0, 0.0); out_len];
    #[cfg(target_arch = "x86_64")]
    {
        if out_len >= 4
            && order >= 4
            && std::arch::is_x86_feature_detected!("avx2")
            && std::arch::is_x86_feature_detected!("fma")
        {
            // SAFETY: feature detection just confirmed AVX2 + FMA.
            unsafe { fir_complex_real_avx2(&buf, taps_rev, &mut out) };
            if tail_len == 0 {
                tail.clear();
            } else {
                *tail = buf[buf.len() - tail_len..].to_vec();
            }
            return out;
        }
    }
    for (n, o) in out.iter_mut().enumerate() {
        let win = &buf[n..n + order];
        let mut re = 0.0f32;
        let mut im = 0.0f32;
        for (s, c) in win.iter().zip(taps_rev.iter()) {
            re += s.re * c;
            im += s.im * c;
        }
        *o = Complex32::new(re, im);
    }
    if tail_len == 0 {
        tail.clear();
    } else {
        *tail = buf[buf.len() - tail_len..].to_vec();
    }
    out
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2,fma")]
unsafe fn fir_complex_real_avx2(buf: &[Complex32], taps: &[f32], out: &mut [Complex32]) {
    use std::arch::x86_64::*;
    let out_len = out.len();
    let h = taps.len();
    let bp = buf.as_ptr() as *const f32;
    let tp = taps.as_ptr();
    let op = out.as_mut_ptr() as *mut f32;
    let k_vec = (h / 4) * 4;
    let mut n = 0usize;
    while n + 4 <= out_len {
        let x0 = bp.add(n * 2);
        let x1 = x0.add(2);
        let x2 = x0.add(4);
        let x3 = x0.add(6);
        let mut a0 = _mm256_setzero_ps();
        let mut a1 = _mm256_setzero_ps();
        let mut a2 = _mm256_setzero_ps();
        let mut a3 = _mm256_setzero_ps();
        let mut k = 0usize;
        while k < k_vec {
            let cv = _mm_loadu_ps(tp.add(k));
            let lo = _mm_unpacklo_ps(cv, cv);
            let hi = _mm_unpackhi_ps(cv, cv);
            let vc = _mm256_insertf128_ps(_mm256_castps128_ps256(lo), hi, 1);
            a0 = _mm256_fmadd_ps(_mm256_loadu_ps(x0.add(2 * k)), vc, a0);
            a1 = _mm256_fmadd_ps(_mm256_loadu_ps(x1.add(2 * k)), vc, a1);
            a2 = _mm256_fmadd_ps(_mm256_loadu_ps(x2.add(2 * k)), vc, a2);
            a3 = _mm256_fmadd_ps(_mm256_loadu_ps(x3.add(2 * k)), vc, a3);
            k += 4;
        }
        let mut lanes = [0.0f32; 8];
        let mut vals = [(0.0f32, 0.0f32); 4];
        let accs = [a0, a1, a2, a3];
        let xs = [x0, x1, x2, x3];
        for j in 0..4 {
            _mm256_storeu_ps(lanes.as_mut_ptr(), accs[j]);
            let mut re = lanes[0] + lanes[2] + lanes[4] + lanes[6];
            let mut im = lanes[1] + lanes[3] + lanes[5] + lanes[7];
            let xp = xs[j];
            let mut kk = k_vec;
            while kk < h {
                let c = *tp.add(kk);
                re += *xp.add(2 * kk) * c;
                im += *xp.add(2 * kk + 1) * c;
                kk += 1;
            }
            vals[j] = (re, im);
        }
        for j in 0..4 {
            *op.add((n + j) * 2) = vals[j].0;
            *op.add((n + j) * 2 + 1) = vals[j].1;
        }
        n += 4;
    }
    while n < out_len {
        let xp = bp.add(n * 2);
        let mut re = 0.0f32;
        let mut im = 0.0f32;
        let mut kk = 0usize;
        while kk < h {
            let c = *tp.add(kk);
            re += *xp.add(2 * kk) * c;
            im += *xp.add(2 * kk + 1) * c;
            kk += 1;
        }
        *op.add(n * 2) = re;
        *op.add(n * 2 + 1) = im;
        n += 1;
    }
}

pub(crate) struct FastStage {
    factor: usize,
    tpp: usize,
    length: usize,
    /// Reversed linear filter taps `hc[length-1-k]` for k in 0..length.
    taps: Vec<Complex32>,
    tail: Vec<Complex32>,
    scratch: Vec<Complex32>,
    n_total: u64,
}

impl FastStage {
    pub(crate) fn new(sr_in: f64, factor: usize, fc: f64, shift_hz: f64) -> Self {
        let (h, tpp) = design_fast_stage(sr_in, factor, fc);
        let length = factor * tpp;
        let mut hc: Vec<Complex32> = h.iter().map(|v| Complex32::new(*v, 0.0)).collect();
        if shift_hz != 0.0 {
            for (k, v) in hc.iter_mut().enumerate() {
                let ang = 2.0 * PI * shift_hz * k as f64 / sr_in;
                let (s, c) = ang.sin_cos();
                *v = Complex32::new(v.re * c as f32, v.re * s as f32);
            }
        }
        let taps: Vec<Complex32> = (0..length).map(|k| hc[length - 1 - k]).collect();
        Self {
            factor,
            tpp,
            length,
            taps,
            tail: vec![Complex32::new(0.0, 0.0); length],
            scratch: Vec::with_capacity(length),
            n_total: 0,
        }
    }

    pub(crate) fn factor(&self) -> usize {
        self.factor
    }

    /// Drop streaming history (used when the receiver switches back to full
    /// compute mode after a spectrum-only pass).
    pub(crate) fn reset(&mut self) {
        self.tail.fill(Complex32::new(0.0, 0.0));
        self.scratch.clear();
        self.n_total = 0;
    }

    pub(crate) fn process(&mut self, x: &[Complex32]) -> Vec<Complex32> {
        let n = x.len();
        if n == 0 {
            return Vec::new();
        }
        let a = self.factor;
        let length = self.length;
        let prev = self.n_total as i64;
        let m0 = (prev + a as i64 - 1) / a as i64;
        let m1 = (prev + n as i64 - 1) / a as i64;
        let out_n = (m1 - m0 + 1).max(0) as usize;
        let rel = (m0 * a as i64 - prev) as usize;
        let total = length + n;
        let mut out = Vec::with_capacity(out_n);
        let taps = &self.taps;
        for j in 0..out_n {
            let start = rel + j * a + 1;
            if start >= total {
                out.push(Complex32::new(0.0, 0.0));
                continue;
            }
            let count = length.min(total - start);
            let acc = if start >= length {
                let xi = start - length;
                complex_fir_dot(&x[xi..xi + count], &taps[..count])
            } else {
                // Only the first few outputs of a block cross the tail.
                let first = length - start;
                let have_x = count.saturating_sub(first);
                self.scratch.clear();
                self.scratch.extend_from_slice(&self.tail[start..length]);
                self.scratch.extend_from_slice(&x[..have_x]);
                complex_fir_dot(&self.scratch[..first + have_x], &taps[..first + have_x])
            };
            out.push(acc);
        }
        // update tail: last `length` samples of (tail + x)
        if n >= length {
            self.tail.copy_from_slice(&x[n - length..]);
        } else {
            self.tail.copy_within(n.., 0);
            let start = length - n;
            self.tail[start..].copy_from_slice(x);
        }
        self.n_total += n as u64;
        out
    }
}
