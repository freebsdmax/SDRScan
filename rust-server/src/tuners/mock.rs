// SPDX-License-Identifier: GPL-3.0-or-later
//! Synthetic SDR used for development without hardware (port of tuners/mock.py).
use super::base::{AudioChunk, SdrDevice, SPECTRUM_HI_DB, SPECTRUM_LO_DB};
use crate::models::SdrInfo;
use async_trait::async_trait;
use rand::Rng;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::Mutex;

const SR: u32 = 16000;
const CHUNK: usize = (SR as usize) / 10;
const SPECTRUM_SPAN: f64 = 240_000.0;

pub struct MockDevice {
    info: Mutex<SdrInfo>,
    freq: AtomicU64,
    mode: Mutex<String>,
    phase: Mutex<f64>,
    offset: Mutex<i64>,
    bins: AtomicUsize,
    span: Mutex<f64>,
    bandwidth: Mutex<Option<u32>>,
    waterfall_avg: Mutex<u32>,
    waterfall_flatten: Mutex<bool>,
}

impl MockDevice {
    pub fn new(dev_id: &str) -> Self {
        Self {
            info: Mutex::new(SdrInfo {
                id: dev_id.into(),
                name: "Mock SDR (demo)".into(),
                driver: "mock".into(),
                min_freq: 24_000_000,
                max_freq: 1_700_000_000,
                sample_rate: 240_000,
                connected: true,
                tuner: "mock".into(),
                max_sample_rate: 3_200_000,
                gain_db: None,
            }),
            freq: AtomicU64::new(145_500_000),
            mode: Mutex::new("nfm".into()),
            phase: Mutex::new(0.0),
            offset: Mutex::new(0),
            bins: AtomicUsize::new(1024),
            span: Mutex::new(SPECTRUM_SPAN),
            bandwidth: Mutex::new(None),
            waterfall_avg: Mutex::new(2),
            waterfall_flatten: Mutex::new(true),
        }
    }

    fn busy(&self) -> bool {
        let slot = (now_secs() / 5.0).floor() as i64;
        let freq = self.freq.load(Ordering::Relaxed) as i64;
        ((freq / 12_500) + slot) % 4 == 0
    }

    fn spectrum(&self, active: bool) -> Vec<u8> {
        let bins = self.bins.load(Ordering::Relaxed);
        let span = *self.span.lock().unwrap();
        let freq = self.freq.load(Ordering::Relaxed);
        let slot = (freq / 12_500) as i64;
        let offset_hz = ((slot % 7) - 3) as f64 * 25_000.0;
        let peak_pos = bins as f64 / 2.0 + offset_hz / span * bins as f64;
        let peak_db = if active { 24.0 } else { 1.0 };
        let mut rng = rand::thread_rng();
        let mut out = vec![0u8; bins];
        for i in 0..bins {
            let mut db = rng.gen_range(0.0..4.0) - 5.0 * (i as f64 - bins as f64 / 2.0).abs() / (bins as f64 / 2.0);
            let d = (i as f64 - peak_pos).abs();
            if active && d < 16.0 {
                db = db.max(peak_db - d * d * 0.3);
            } else if d < 2.0 {
                db = db.max(2.0 - d * 2.0);
            }
            let scaled = (db - SPECTRUM_LO_DB) / (SPECTRUM_HI_DB - SPECTRUM_LO_DB);
            out[i] = (scaled * 255.0).clamp(0.0, 255.0) as u8;
        }
        out
    }
}

fn now_secs() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

#[async_trait]
impl SdrDevice for MockDevice {
    fn info(&self) -> SdrInfo {
        self.info.lock().unwrap().clone()
    }

    async fn open(&self) -> Result<(), String> {
        Ok(())
    }
    async fn close(&self) -> Result<(), String> {
        Ok(())
    }

    async fn tune(&self, freq: u64, mode: &str) -> Result<(), String> {
        self.freq.store(freq, Ordering::Relaxed);
        *self.mode.lock().unwrap() = mode.to_string();
        *self.offset.lock().unwrap() = 0;
        Ok(())
    }

    fn set_offset(&self, hz: i64) -> bool {
        *self.offset.lock().unwrap() = hz;
        true
    }

    fn set_spectrum_bins(&self, bins: usize) {
        if (128..=4096).contains(&bins) && bins.is_power_of_two() {
            self.bins.store(bins, Ordering::Relaxed);
        }
    }

    fn set_bandwidth(&self, hz: Option<u32>) {
        match hz {
            None => *self.bandwidth.lock().unwrap() = None,
            Some(v) if (500..=250_000).contains(&v) => *self.bandwidth.lock().unwrap() = Some(v),
            _ => {}
        }
    }

    fn set_waterfall_config(&self, avg: Option<u32>, flatten: Option<bool>) {
        if let Some(a) = avg {
            *self.waterfall_avg.lock().unwrap() = a.clamp(1, 12);
        }
        if let Some(f) = flatten {
            *self.waterfall_flatten.lock().unwrap() = f;
        }
    }

    async fn set_gain(&self, db: Option<f64>) -> bool {
        match db {
            None => {
                self.info.lock().unwrap().gain_db = None;
                true
            }
            Some(v) if v.is_finite() => {
                self.info.lock().unwrap().gain_db = Some((v.clamp(0.0, 50.0) * 10.0).round() / 10.0);
                true
            }
            _ => false,
        }
    }

    async fn set_sample_rate(&self, hz: u32) -> bool {
        if (240_000..=3_200_000).contains(&hz) {
            *self.span.lock().unwrap() = hz as f64;
            self.info.lock().unwrap().sample_rate = hz as u64;
            true
        } else {
            false
        }
    }

    fn sample_rate(&self) -> u32 {
        self.info.lock().unwrap().sample_rate as u32
    }

    async fn read(&self) -> Result<AudioChunk, String> {
        tokio::time::sleep(std::time::Duration::from_millis(100)).await;
        let active = self.busy();
        let amp = if active { 0.28 } else { 0.008 };
        let mut rng = rand::thread_rng();
        let rssi = (if active { -53.0 } else { -79.0 }) + rng.gen_range(-1.5..1.5);
        let freq = self.freq.load(Ordering::Relaxed);
        let tone = 400 + (freq / 12_500) % 900;
        let step = 2.0 * std::f64::consts::PI * tone as f64 / SR as f64;
        let mut phase = self.phase.lock().unwrap();
        let mut pcm = Vec::with_capacity(CHUNK * 2);
        for _ in 0..CHUNK {
            *phase += step;
            let mut v = amp * phase.sin() + rng.gen_range(-0.01..0.01);
            v = v.clamp(-1.0, 1.0);
            pcm.extend_from_slice(&((v * 32767.0) as i16).to_le_bytes());
        }
        drop(phase);
        let spectrum = self.spectrum(active);
        Ok(AudioChunk {
            pcm,
            rssi,
            ts: now_secs(),
            spectrum: Some(spectrum.clone()),
            spectrum_bins: spectrum.len(),
            spectrum_span_hz: *self.span.lock().unwrap(),
            noise_db: Some(-79.0),
            ..Default::default()
        })
    }
}
