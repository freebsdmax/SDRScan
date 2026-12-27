// SPDX-License-Identifier: GPL-3.0-or-later
//! UVD (``УВД``) 740 MHz protocol decoder (port of app/uvd.py).
//!
//! The protocol/format follows the open-source ``dump740`` project
//! (Copyright (c) 2016 Alexandr Ivanov, GPL-3.0-or-later,
//! https://github.com/SkyRzn/dump740), reimplemented for SDR Scan.
//!
//! UVD messages are short amplitude-coded pulse trains sent around 740 MHz.
//! The decoder works on raw 8-bit interleaved IQ (``cu8``) at a nominal
//! 2 MS/s.  Higher integer sample rates (for example 8 MS/s from a Fobos SDR)
//! are box-car averaged and decimated to 2 MS/s first; non-integer rates use
//! linear resampling.
use chrono::Local;
use serde_json::{json, Map, Value};
use std::collections::VecDeque;
use std::sync::{Mutex, OnceLock};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

pub const UVD_FREQ_HZ: u64 = 740_000_000;
pub const UVD_NOMINAL_RATE: f64 = 2_000_000.0;
pub const UVD_MAX_RECENT: usize = 100;

// dump740 protocol constants (timing offsets are in 2 MS/s samples, 0.5 us).
pub const TYPE_ZK1: u8 = 1;
pub const TYPE_ZK2: u8 = 2;
pub const TYPE_ZK3: u8 = 3;
const TIMINGS_ZK1: [usize; 4] = [28, 45, 61, 85];
const TIMINGS_ZK2: [usize; 4] = [22, 50, 66, 82];
const TIMINGS_ZK3: [usize; 4] = [36, 56, 80, 88];
const MAG_SCALE: f32 = 363.45;

// A complete message occupies at most 728 dump740 samples.  Keep a little
// margin because pulse() may return the right sample of a two-sample peak, and
// overlap blocks by this many samples so messages crossing block boundaries
// are decoded exactly once.
const MSG_SPAN: usize = 760;
const TAIL_SAMPLES: usize = 800;
const SKIP_AFTER_LAST_PULSE: usize = 641; // dump740: i = last_pulse + 640, then i++

pub fn type_name(kind: u8) -> &'static str {
    match kind {
        TYPE_ZK1 => "ZK1",
        TYPE_ZK2 => "ZK2",
        TYPE_ZK3 => "ZK3",
        _ => "?",
    }
}

fn timings(kind: u8) -> Option<&'static [usize; 4]> {
    match kind {
        TYPE_ZK1 => Some(&TIMINGS_ZK1),
        TYPE_ZK2 => Some(&TIMINGS_ZK2),
        TYPE_ZK3 => Some(&TIMINGS_ZK3),
        _ => None,
    }
}

/// Decode dump740's little-endian 4-bit decimal nibbles.
pub fn bcd_decode(data: u32, digits: u32) -> u32 {
    let mut data = data;
    let mut value: u32 = 0;
    let mut place: u32 = 1;
    for _ in 0..digits {
        value += (data & 0xF) * place;
        data >>= 4;
        place *= 10;
    }
    value
}

/// Decode the fields/details of one 20-bit UVD message payload.
pub fn decode_fields(kind: u8, data: u32) -> (Map<String, Value>, String) {
    let data = data & 0xFFFFF;
    let mut fields = Map::new();
    fields.insert("data".into(), Value::String(format!("{data:05x}")));
    match kind {
        TYPE_ZK1 => {
            let code = data & 0xFFFFF;
            fields.insert("code".into(), Value::String(format!("{code:05x}")));
            (fields, format!("Код: {code:05x}"))
        }
        TYPE_ZK2 => {
            let raw_fuel = (data >> 16) & 0xF;
            let fuel = if raw_fuel <= 10 {
                raw_fuel * 5
            } else {
                (raw_fuel - 10) * 10 + 50
            };
            let alt_type = (data >> 14) & 1;
            let altitude = bcd_decode(data & 0x3FFF, 4) * 10;
            fields.insert("fuel_percent".into(), json!(fuel));
            fields.insert(
                "altitude_type".into(),
                json!(if alt_type != 0 { "absolute" } else { "relative" }),
            );
            fields.insert("altitude_m".into(), json!(altitude));
            let kind_text = if alt_type != 0 { "абс." } else { "відн." };
            (
                fields,
                format!("Висота: {altitude} м ({kind_text}) · Паливо: {fuel}%"),
            )
        }
        TYPE_ZK3 => {
            let speed = bcd_decode(data & 0x3FF, 3) * 10;
            let angle = bcd_decode((data >> 10) & 0x3FF, 3);
            fields.insert("speed_kmh".into(), json!(speed));
            fields.insert("angle_deg".into(), json!(angle));
            (
                fields,
                format!("Швидкість: {speed} км/год · Курс: {angle}°"),
            )
        }
        _ => (fields, String::new()),
    }
}

static MONO_START: OnceLock<Instant> = OnceLock::new();

fn monotonic_now() -> f64 {
    MONO_START.get_or_init(Instant::now).elapsed().as_secs_f64()
}

/// Convert interleaved unsigned 8-bit IQ to dump740 magnitude samples.
pub fn cu8_to_mag(raw: &[u8], sample_rate: f64) -> Vec<u16> {
    if raw.is_empty() {
        return Vec::new();
    }
    let n = (raw.len() / 2) * 2;
    if n < 2 {
        return Vec::new();
    }
    let n_samples = n / 2;
    let mut i: Vec<f32> = Vec::with_capacity(n_samples);
    let mut q: Vec<f32> = Vec::with_capacity(n_samples);
    for pair in raw[..n].chunks_exact(2) {
        i.push(pair[0] as f32 - 127.5);
        q.push(pair[1] as f32 - 127.5);
    }
    let mut rate = sample_rate;
    if !rate.is_finite() || rate <= 0.0 {
        rate = UVD_NOMINAL_RATE;
    }
    let ratio = rate / UVD_NOMINAL_RATE;
    if (ratio - 1.0).abs() > 0.01 {
        let k_req = ratio.round_ties_even();
        let k_ok = k_req >= 2.0
            && (ratio - k_req).abs() <= (0.02 * ratio).max(0.01);
        if k_ok {
            // Fast box-car decimation for integer multiples (e.g. Fobos 8 -> 2).
            let k = k_req as usize;
            let usable = (i.len() / k) * k;
            if usable == 0 {
                return Vec::new();
            }
            let out_len = usable / k;
            let mut ni = Vec::with_capacity(out_len);
            let mut nq = Vec::with_capacity(out_len);
            for chunk in i[..usable].chunks_exact(k) {
                let mut sum = 0.0f32;
                for v in chunk {
                    sum += *v;
                }
                ni.push(sum / k as f32);
            }
            for chunk in q[..usable].chunks_exact(k) {
                let mut sum = 0.0f32;
                for v in chunk {
                    sum += *v;
                }
                nq.push(sum / k as f32);
            }
            i = ni;
            q = nq;
        } else {
            // Fallback for non-integer rates: linear resampling to 2 MS/s.
            let out_len = (i.len() as f64 / ratio) as usize;
            if out_len == 0 {
                return Vec::new();
            }
            let len = i.len();
            let max_lo = len.saturating_sub(2);
            let mut ni = Vec::with_capacity(out_len);
            let mut nq = Vec::with_capacity(out_len);
            for idx in 0..out_len {
                let pos = idx as f64 * ratio;
                let lo_raw = pos.floor() as i64;
                let lo = lo_raw.clamp(0, max_lo as i64) as usize;
                let frac = (pos - lo_raw as f64) as f32;
                let hi = (lo + 1).min(len - 1);
                ni.push(i[lo] * (1.0 - frac) + i[hi] * frac);
                nq.push(q[lo] * (1.0 - frac) + q[hi] * frac);
            }
            i = ni;
            q = nq;
        }
    }
    let mut out = Vec::with_capacity(i.len());
    for (re, im) in i.iter().zip(q.iter()) {
        let val = re.hypot(*im) * MAG_SCALE;
        let rounded = val.round_ties_even().clamp(0.0, 65535.0);
        out.push(rounded as u16);
    }
    out
}

fn read_data(a: &[i32], last_pulse: usize) -> Option<u32> {
    let base = last_pulse + 8;
    let mut r1: u32 = 0;
    let mut r2: u32 = 0;
    for bit in 0..20usize {
        let idx = base + bit * 16;
        if idx + 328 >= a.len() {
            return None;
        }
        if a[idx] > a[idx + 8] {
            r1 |= 1 << bit;
        }
        if a[idx + 320] > a[idx + 328] {
            r2 |= 1 << bit;
        }
    }
    if r1 != r2 {
        None
    } else {
        Some(r1)
    }
}

/// Scan a magnitude buffer for complete UVD messages.
///
/// Returns the global sample index to resume scanning from next time and the
/// decoded `(kind, data)` pairs in stream order.
fn scan_buffer(
    buf: &[u16],
    g0: i64,
    start_global: i64,
) -> (i64, Vec<(u8, u32)>) {
    let n = buf.len();
    if n < MSG_SPAN + 2 {
        return (start_global, Vec::new());
    }
    let a: Vec<i32> = buf.iter().map(|v| *v as i32).collect();

    // pair_ok[p] == bool(pulse(buf, p)): p is the left sample of a pair.
    let mut pair_ok = vec![false; n];
    if n >= 4 {
        for p in 1..n - 2 {
            let high = (a[p] + a[p + 1]) >> 2;
            if a[p - 1] < high && a[p + 2] < high {
                pair_ok[p] = true;
            }
        }
    }

    if n <= MSG_SPAN {
        return (start_global, Vec::new());
    }
    let limit = n - MSG_SPAN;

    // At each possible start choose the first matching message type in
    // dump740's priority order ZK1 > ZK2 > ZK3.
    let mut type_at = vec![0i8; n];
    for kind in [TYPE_ZK3, TYPE_ZK2, TYPE_ZK1] {
        let timing = timings(kind).unwrap();
        for idx in 1..=limit {
            if !pair_ok[idx] {
                continue;
            }
            let mut ok = true;
            for &off in timing.iter() {
                if idx + off >= n || !pair_ok[idx + off] {
                    ok = false;
                    break;
                }
            }
            if ok {
                type_at[idx] = kind as i8;
            }
        }
    }

    let cand: Vec<usize> = (0..n).filter(|&i| type_at[i] != 0).collect();
    if cand.is_empty() {
        return (start_global.max(g0 + limit as i64 + 1), Vec::new());
    }

    let local = 1i64.max(start_global - g0);
    let mut next_i = local;
    let mut found: Vec<(u8, u32)> = Vec::new();
    for raw_i in cand {
        let i = raw_i as i64;
        if i < next_i {
            continue;
        }
        if i > limit as i64 {
            break;
        }
        let kind = type_at[raw_i] as u8;
        let timing = timings(kind).unwrap();
        let last_pair = raw_i + timing[timing.len() - 1];
        let last_pulse = if a[last_pair] > a[last_pair + 1] {
            last_pair
        } else {
            last_pair + 1
        };
        let Some(data) = read_data(&a, last_pulse) else {
            // dump740 does not skip ahead when the duplicated data halves
            // disagree; the next candidate is simply the following sample.
            continue;
        };
        found.push((kind, data));
        next_i = last_pulse as i64 + SKIP_AFTER_LAST_PULSE as i64;
    }
    (g0 + next_i.max(limit as i64 + 1), found)
}

struct Inner {
    max_recent: usize,
    recent: VecDeque<Value>,
    next_id: u64,
    total_messages: u64,
    total_samples: i64,
    next_scan: i64,
    tail: Vec<u16>,
    last_feed_ts: f64,
    last_feed_at: Option<Instant>,
}

/// Decode a stream of cu8 IQ chunks into UVD protocol messages.
pub struct UvdDecoder {
    inner: Mutex<Inner>,
}

impl Default for UvdDecoder {
    fn default() -> Self {
        Self::new()
    }
}

impl UvdDecoder {
    pub fn new() -> Self {
        Self::with_max_recent(UVD_MAX_RECENT)
    }

    pub fn with_max_recent(max_recent: usize) -> Self {
        let max_recent = max_recent.max(1);
        Self {
            inner: Mutex::new(Inner {
                max_recent,
                recent: VecDeque::with_capacity(max_recent.min(1024)),
                next_id: 1,
                total_messages: 0,
                total_samples: 0,
                next_scan: 0,
                tail: Vec::new(),
                last_feed_ts: 0.0,
                last_feed_at: None,
            }),
        }
    }

    pub fn reset(&self, keep_messages: bool) {
        let mut inner = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        inner.tail.clear();
        inner.total_samples = 0;
        inner.next_scan = 0;
        inner.last_feed_ts = 0.0;
        inner.last_feed_at = None;
        if !keep_messages {
            inner.recent.clear();
            inner.next_id = 1;
            inner.total_messages = 0;
        }
    }

    /// Decode one raw cu8 IQ block and return newly decoded messages.
    pub fn feed(&self, raw: &[u8], sample_rate: f64) -> Vec<Value> {
        if raw.is_empty() {
            return Vec::new();
        }
        let mut inner = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let mag = cu8_to_mag(raw, sample_rate);
        if mag.is_empty() {
            return Vec::new();
        }
        let chunk_start = inner.total_samples;
        let tail_len = inner.tail.len() as i64;
        let mut buf: Vec<u16> = Vec::with_capacity(inner.tail.len() + mag.len());
        buf.extend_from_slice(&inner.tail);
        buf.extend_from_slice(&mag);
        let g0 = chunk_start - tail_len;

        let now_sys = SystemTime::now();
        let now_ts = now_sys
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0);
        let time_text = chrono::DateTime::<Local>::from(now_sys)
            .format("%H:%M:%S%.3f")
            .to_string();

        let (next_scan, decoded) = scan_buffer(&buf, g0, inner.next_scan);
        inner.next_scan = next_scan;
        inner.total_samples = chunk_start + mag.len() as i64;
        let tail_start = buf.len().saturating_sub(TAIL_SAMPLES);
        inner.tail.clear();
        inner.tail.extend_from_slice(&buf[tail_start..]);
        inner.last_feed_ts = monotonic_now();
        inner.last_feed_at = Some(Instant::now());

        let mut new_messages: Vec<Value> = Vec::with_capacity(decoded.len());
        for (kind, data) in decoded {
            let msg_id = inner.next_id;
            inner.next_id += 1;
            inner.total_messages += 1;
            let (fields, details) = decode_fields(kind, data);
            let raw_value = ((kind as u32 & 0xFF) << 24) | (data & 0xFFFFF);
            let mut msg = Map::new();
            msg.insert("id".into(), json!(msg_id));
            msg.insert("ts".into(), json!(now_ts));
            msg.insert("time".into(), json!(time_text));
            msg.insert("type".into(), json!(type_name(kind)));
            msg.insert("raw".into(), json!(format!("*{raw_value:08x};")));
            msg.insert("details".into(), json!(details));
            for (k, v) in fields {
                msg.insert(k, v);
            }
            let value = Value::Object(msg);
            if inner.recent.len() >= inner.max_recent {
                inner.recent.pop_front();
            }
            inner.recent.push_back(value.clone());
            new_messages.push(value);
        }
        new_messages
    }

    /// Return counters plus recent messages, newest first.
    pub fn snapshot(&self) -> Value {
        let inner = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let messages: Vec<Value> = inner.recent.iter().rev().cloned().collect();
        let last_ts = inner
            .recent
            .back()
            .and_then(|m| m.get("ts"))
            .cloned()
            .unwrap_or(Value::Null);
        json!({
            "messages": messages,
            "messages_total": inner.total_messages,
            "last_message_ts": last_ts,
        })
    }

    /// Monotonic timestamp of the last successful feed (0.0 when none).
    #[allow(dead_code)]
    pub fn last_feed_ts(&self) -> f64 {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .last_feed_ts
    }

    /// Whether IQ was fed within `within` seconds.
    pub fn last_feed_recent(&self, within: std::time::Duration) -> bool {
        let inner = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        if inner.last_feed_ts <= 0.0 {
            return false;
        }
        inner
            .last_feed_at
            .map(|t| t.elapsed() < within)
            .unwrap_or(false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const HIGH: (u8, u8) = (220, 220);
    const LOW: (u8, u8) = (127, 127);

    fn cu8_buffer(n_samples: usize, pulses: &[usize]) -> Vec<u8> {
        let mut out = vec![0u8; n_samples * 2];
        for pair in out.chunks_exact_mut(2) {
            pair[0] = LOW.0;
            pair[1] = LOW.1;
        }
        for &index in pulses {
            out[index * 2] = HIGH.0;
            out[index * 2 + 1] = HIGH.1;
        }
        out
    }

    fn message_pulses(kind: u8, data: u32, start: usize) -> Vec<usize> {
        let timing = timings(kind).expect("known kind");
        let mut pulses = vec![start];
        pulses.extend(timing.iter().map(|off| start + off));
        let last_pulse = start + timing[timing.len() - 1];
        for bit in 0..20usize {
            if (data >> bit) & 1 != 0 {
                // Both redundant copies of the 20-bit data field.
                pulses.push(last_pulse + 8 + bit * 16);
                pulses.push(last_pulse + 8 + bit * 16 + 320);
            }
        }
        pulses
    }

    fn s(v: &Value, key: &str) -> String {
        v.get(key)
            .and_then(|x| x.as_str())
            .unwrap_or("")
            .to_string()
    }

    fn i(v: &Value, key: &str) -> i64 {
        v.get(key).and_then(|x| x.as_i64()).unwrap_or(-999999)
    }

    #[test]
    fn decode_all_message_types_parity_with_python() {
        // ZK1 code field; ZK2 altitude 12340 m absolute / fuel 5 %;
        // ZK3 speed 880 km/h / angle 125 deg.  Same vectors and expected
        // strings as Python server/core/app/uvd.py & tests/test_uvd.py.
        let zk1 = 0xABCDE;
        let zk2 = (0x1 << 16) | (1 << 14) | 0x1234;
        let zk3 = 0x088 | (0x125 << 10);
        let mut pulses: Vec<usize> = Vec::new();
        pulses.extend(message_pulses(TYPE_ZK1, zk1, 50));
        pulses.extend(message_pulses(TYPE_ZK2, zk2, 950));
        pulses.extend(message_pulses(TYPE_ZK3, zk3, 1900));
        let raw = cu8_buffer(3200, &pulses);

        let decoder = UvdDecoder::new();
        let messages = decoder.feed(&raw, 2_000_000.0);
        assert_eq!(
            messages.iter().map(|m| s(m, "type")).collect::<Vec<_>>(),
            vec!["ZK1", "ZK2", "ZK3"]
        );
        assert_eq!(s(&messages[0], "code"), "abcde");
        assert_eq!(s(&messages[0], "data"), "abcde");
        assert_eq!(s(&messages[0], "raw"), format!("*{:08x};", (1 << 24) | zk1));
        assert_eq!(s(&messages[0], "details"), "Код: abcde");
        assert_eq!(i(&messages[0], "id"), 1);

        assert_eq!(i(&messages[1], "altitude_m"), 12340);
        assert_eq!(s(&messages[1], "altitude_type"), "absolute");
        assert_eq!(i(&messages[1], "fuel_percent"), 5);
        assert_eq!(s(&messages[1], "data"), "15234");
        assert_eq!(s(&messages[1], "raw"), "*02015234;");
        assert_eq!(
            s(&messages[1], "details"),
            "Висота: 12340 м (абс.) · Паливо: 5%"
        );

        assert_eq!(i(&messages[2], "speed_kmh"), 880);
        assert_eq!(i(&messages[2], "angle_deg"), 125);
        assert_eq!(s(&messages[2], "data"), "49488");
        assert_eq!(s(&messages[2], "raw"), "*03049488;");
        assert_eq!(
            s(&messages[2], "details"),
            "Швидкість: 880 км/год · Курс: 125°"
        );

        for m in &messages {
            assert!(m.get("ts").and_then(|v| v.as_f64()).unwrap_or(0.0) > 0.0);
            let time = s(m, "time");
            assert_eq!(time.len(), 12, "HH:MM:SS.mmm");
            assert_eq!(time.as_bytes()[2], b':');
            assert_eq!(time.as_bytes()[5], b':');
            assert_eq!(time.as_bytes()[8], b'.');
        }

        let snap = decoder.snapshot();
        assert_eq!(i(&snap, "messages_total"), 3);
        let recent = snap.get("messages").and_then(|v| v.as_array()).unwrap();
        assert_eq!(
            recent.iter().map(|m| s(m, "type")).collect::<Vec<_>>(),
            vec!["ZK3", "ZK2", "ZK1"]
        );
        assert_eq!(i(&snap, "last_message_ts"), i(&messages[2], "ts"));
        assert_eq!(snap["last_message_ts"], messages[2]["ts"]);
        assert!(decoder.last_feed_recent(std::time::Duration::from_secs(2)));
    }

    #[test]
    fn decodes_message_split_across_feeds() {
        let zk3 = 0x045 | (0x310 << 10);
        let start = 300;
        let pulses = message_pulses(TYPE_ZK3, zk3, start);
        let raw = cu8_buffer(1400, &pulses);
        let decoder = UvdDecoder::new();
        let split = (start + 40) * 2;
        let mut messages = decoder.feed(&raw[..split], 2_000_000.0);
        messages.extend(decoder.feed(&raw[split..], 2_000_000.0));
        assert_eq!(messages.len(), 1);
        assert_eq!(i(&messages[0], "speed_kmh"), 450);
        assert_eq!(i(&messages[0], "angle_deg"), 310);
        assert_eq!(s(&messages[0], "raw"), "*030c4045;");
        assert_eq!(s(&messages[0], "data"), "c4045");
        assert_eq!(
            s(&messages[0], "details"),
            "Швидкість: 450 км/год · Курс: 310°"
        );
    }

    #[test]
    fn accepts_fobos_8msps_cu8_by_decimating() {
        let zk2 = (0x6 << 16) | 0x0456; // fuel nibble 6 -> 30 %, relative 4560 m
        let pulses = message_pulses(TYPE_ZK2, zk2, 100);
        let base = cu8_buffer(1400, &pulses);
        let mut wide = Vec::with_capacity(base.len() * 4);
        for pair in base.chunks_exact(2) {
            for _ in 0..4 {
                wide.extend_from_slice(pair);
            }
        }
        let decoder = UvdDecoder::new();
        let messages = decoder.feed(&wide, 8_000_000.0);
        assert_eq!(messages.len(), 1);
        assert_eq!(i(&messages[0], "altitude_m"), 4560);
        assert_eq!(s(&messages[0], "altitude_type"), "relative");
        assert_eq!(i(&messages[0], "fuel_percent"), 30);
        assert_eq!(s(&messages[0], "raw"), "*02060456;");
        assert_eq!(
            s(&messages[0], "details"),
            "Висота: 4560 м (відн.) · Паливо: 30%"
        );

        // Magnitude parity with Python reference values for the same chunk.
        let mag = cu8_to_mag(&base, 2_000_000.0);
        assert_eq!(mag.len(), 1400);
        assert_eq!(mag[0], 257);
        assert_eq!(mag[100], 47545);
        assert_eq!(mag[101], 257);
        let wide_mag = cu8_to_mag(&wide, 8_000_000.0);
        assert_eq!(wide_mag.len(), 1400);
        assert_eq!(wide_mag[0], 257);
        assert_eq!(wide_mag[100], 47545);
    }

    #[test]
    fn magnitude_pipeline_parity_with_python_reference() {
        let raw: Vec<u8> = (0..256usize).map(|i| ((i * 37 + 11) % 256) as u8).collect();
        let expect_2m = vec![
            51261, 15575, 27403, 56320, 31292, 12572, 47227, 48234, 13267, 30314, 56292,
            28369, 14775, 50251, 45215, 11334, 33256, 56433, 25484, 17250, 53283, 42205, 9997,
            36222, 56741, 22652, 19895, 56320, 39206, 9509, 39206, 56320, 19895, 22652, 56741,
            36222, 9997, 42205, 53283, 17250, 25484, 56433, 33256, 11334, 45215, 50251, 14775,
            28369, 56292, 30314, 13267, 48234, 47227, 12572, 31292, 56320, 27403, 15575, 51261,
            44210, 10809, 34243, 56517, 24534, 18116, 54295, 41204, 9729, 37215, 56880, 21724,
            20804, 57038, 38210, 9564, 40204, 55307, 18999, 23589, 56620, 35231, 10360, 43207,
            52272, 16402, 26441, 56367, 32272, 11925, 46220, 49242, 14003, 29339, 56283, 29339,
            14003, 49242, 46220, 11925, 32272, 56367, 26441, 16402, 52272, 43207, 10360, 35231,
            56620, 23589, 18999, 55307, 40204, 9564, 38210, 57038, 20804, 21724, 56880, 37215,
            9729, 41204, 54295, 18116, 24534, 56517, 34243, 10809, 44210,
        ];
        assert_eq!(cu8_to_mag(&raw, 2_000_000.0), expect_2m);
        let expect_4m = vec![
            32764, 26205, 14385, 9523, 13631, 26685, 31782, 26921, 29506, 10574, 11063, 18556,
            24323, 37712, 21263, 12914, 9633, 31481, 24061, 34737, 25344, 15986, 9850, 12242,
            27733, 29826, 28854, 28299, 11622, 10167, 16823, 24966, 35726, 23120, 32178, 9523,
            32893, 22187, 36718, 24625, 17681, 10574, 11063, 28890, 27885, 30802, 27194, 12914,
            9633, 15172, 25758, 33749, 25008, 30802, 9850, 12242, 20348, 23840, 24061, 19445,
            11622, 10167, 30143, 25962,
        ];
        assert_eq!(cu8_to_mag(&raw, 4_000_000.0), expect_4m);
        let expect_8m = vec![
            11980, 11063, 7108, 9850, 9633, 14385, 16442, 16823, 11980, 11063, 7108, 9850,
            9633, 8951, 9633, 7400, 11622, 12832, 7108, 15516, 13631, 8951, 9633, 7400, 11622,
            12832, 7108, 9850, 9633, 8951, 9633, 7400,
        ];
        assert_eq!(cu8_to_mag(&raw, 8_000_000.0), expect_8m);
        let expect_3m = vec![
            51261, 11622, 56320, 14385, 47227, 29826, 30314, 26685, 14775, 9850, 11334, 29506,
            25484, 34737, 42205, 18556, 56741, 9633, 56320, 21263, 39206, 37712, 22652, 31481,
            9997, 11063, 17250, 25344, 33256, 26921, 50251, 12242, 56292, 13631, 48234, 28854,
            31292, 26205, 15575, 10167, 10809, 30143, 24534, 35726, 41204, 19445, 56880, 9523,
            57038, 20348, 40204, 36718, 23589, 30802, 10360, 10574, 16402, 25758, 32272, 27885,
            49242, 12914, 56283, 12914, 49242, 27885, 32272, 25758, 16402, 10574, 10360, 30802,
            23589, 36718, 40204, 20348, 57038, 9523, 56880, 19445, 41204, 35726, 24534, 30143,
            10809,
        ];
        assert_eq!(cu8_to_mag(&raw, 3_000_000.0), expect_3m);
    }

    #[test]
    fn bcd_and_fuel_mapping() {
        assert_eq!(bcd_decode(0x125, 3), 125);
        assert_eq!(bcd_decode(0x1234, 4), 1234);
        let expected = [0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 60, 70, 80, 90, 100];
        for (nibble, want) in expected.iter().enumerate() {
            let (fields, _) = decode_fields(TYPE_ZK2, ((nibble as u32) << 16) | 0x0000);
            assert_eq!(
                fields.get("fuel_percent").and_then(|v| v.as_i64()),
                Some(*want as i64),
                "nibble {nibble}"
            );
        }
        // ZK1/ZK2/ZK3 detail strings parity (also covered above).
        let (f1, d1) = decode_fields(TYPE_ZK1, 0xABCDE);
        assert_eq!(f1["data"], "abcde");
        assert_eq!(f1["code"], "abcde");
        assert_eq!(d1, "Код: abcde");
        let (f2, d2) = decode_fields(TYPE_ZK2, (1 << 16) | (1 << 14) | 0x1234);
        assert_eq!(f2["altitude_m"], 12340);
        assert_eq!(f2["altitude_type"], "absolute");
        assert_eq!(f2["fuel_percent"], 5);
        assert_eq!(d2, "Висота: 12340 м (абс.) · Паливо: 5%");
        let (f3, d3) = decode_fields(TYPE_ZK3, 0x088 | (0x125 << 10));
        assert_eq!(f3["speed_kmh"], 880);
        assert_eq!(f3["angle_deg"], 125);
        assert_eq!(d3, "Швидкість: 880 км/год · Курс: 125°");
    }

    #[test]
    fn message_cap_keeps_newest_100() {
        let mut pulses: Vec<usize> = Vec::new();
        for k in 0..105usize {
            pulses.extend(message_pulses(TYPE_ZK1, (k as u32) & 0xFFFFF, 50 + k * 800));
        }
        let raw = cu8_buffer(50 + 105 * 800 + 800, &pulses);
        let decoder = UvdDecoder::new();
        let messages = decoder.feed(&raw, 2_000_000.0);
        assert_eq!(messages.len(), 105);
        assert_eq!(i(&messages[0], "id"), 1);
        assert_eq!(i(&messages[104], "id"), 105);
        let snap = decoder.snapshot();
        assert_eq!(i(&snap, "messages_total"), 105);
        let recent = snap["messages"].as_array().unwrap();
        assert_eq!(recent.len(), 100);
        assert_eq!(i(&recent[0], "id"), 105);
        assert_eq!(i(&recent[99], "id"), 6);
        assert_eq!(s(&recent[0], "code"), "00068");
        assert_eq!(s(&recent[99], "code"), "00005");
        assert_eq!(snap["last_message_ts"], messages[104]["ts"]);
    }

    #[test]
    fn reset_clear_and_keep_messages() {
        let zk1 = 0x12345;
        let pulses = message_pulses(TYPE_ZK1, zk1, 40);
        let raw = cu8_buffer(1200, &pulses);
        let decoder = UvdDecoder::new();
        assert_eq!(decoder.feed(&raw, 2_000_000.0).len(), 1);
        assert_eq!(decoder.last_feed_ts() > 0.0, true);

        decoder.reset(true);
        assert_eq!(decoder.last_feed_ts(), 0.0);
        assert!(!decoder.last_feed_recent(std::time::Duration::from_secs(2)));
        let snap = decoder.snapshot();
        assert_eq!(i(&snap, "messages_total"), 1);
        assert_eq!(snap["messages"].as_array().unwrap().len(), 1);

        // Re-feeding after keep_messages reset decodes the same chunk again
        // with the next id and does not duplicate anything from the old tail.
        let more = decoder.feed(&raw, 2_000_000.0);
        assert_eq!(more.len(), 1);
        assert_eq!(i(&more[0], "id"), 2);
        assert_eq!(i(&decoder.snapshot(), "messages_total"), 2);

        decoder.reset(false);
        let snap = decoder.snapshot();
        assert_eq!(i(&snap, "messages_total"), 0);
        assert!(snap["messages"].as_array().unwrap().is_empty());
        assert_eq!(snap["last_message_ts"], Value::Null);
        let again = decoder.feed(&raw, 2_000_000.0);
        assert_eq!(i(&again[0], "id"), 1);
    }

    #[test]
    fn empty_and_tiny_inputs_are_safe() {
        let decoder = UvdDecoder::new();
        assert!(decoder.feed(&[], 2_000_000.0).is_empty());
        assert!(decoder.feed(&[1], 2_000_000.0).is_empty());
        assert!(cu8_to_mag(&[], 2_000_000.0).is_empty());
        assert!(cu8_to_mag(&[1], 2_000_000.0).is_empty());
        // Unknown rate falls back to nominal.
        let raw = cu8_buffer(10, &[]);
        assert_eq!(cu8_to_mag(&raw, 0.0).len(), 10);
        assert_eq!(cu8_to_mag(&raw, f64::NAN).len(), 10);
    }
}
