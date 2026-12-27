// SPDX-License-Identifier: GPL-3.0-or-later
//! Minimal streaming WAV writer (PCM16, mono). Port of recorder.py.
use std::fs::File;
use std::io::{Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

pub fn wav_header(sample_rate: u32, channels: u16, bits: u16, data_size: u32) -> [u8; 44] {
    let block_align = channels * bits / 8;
    let byte_rate = sample_rate * block_align as u32;
    let mut h = [0u8; 44];
    h[0..4].copy_from_slice(b"RIFF");
    h[4..8].copy_from_slice(&(36u32.wrapping_add(data_size)).to_le_bytes());
    h[8..12].copy_from_slice(b"WAVE");
    h[12..16].copy_from_slice(b"fmt ");
    h[16..20].copy_from_slice(&16u32.to_le_bytes());
    h[20..22].copy_from_slice(&1u16.to_le_bytes());
    h[22..24].copy_from_slice(&channels.to_le_bytes());
    h[24..28].copy_from_slice(&sample_rate.to_le_bytes());
    h[28..32].copy_from_slice(&byte_rate.to_le_bytes());
    h[32..34].copy_from_slice(&block_align.to_le_bytes());
    h[34..36].copy_from_slice(&bits.to_le_bytes());
    h[36..40].copy_from_slice(b"data");
    h[40..44].copy_from_slice(&data_size.to_le_bytes());
    h
}

pub struct WavWriter {
    file: Option<File>,
    pub path: PathBuf,
    sr: u32,
    ch: u16,
    pub data_bytes: u32,
}

impl WavWriter {
    pub fn create(path: &Path, sample_rate: u32, channels: u16) -> std::io::Result<Self> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let mut file = File::create(path)?;
        file.write_all(&[0u8; 44])?;
        Ok(Self { file: Some(file), path: path.to_path_buf(), sr: sample_rate, ch: channels, data_bytes: 0 })
    }

    pub fn write(&mut self, pcm: &[u8]) {
        if pcm.is_empty() {
            return;
        }
        if let Some(file) = self.file.as_mut() {
            if file.write_all(pcm).is_ok() {
                self.data_bytes = self.data_bytes.wrapping_add(pcm.len() as u32);
            }
        }
    }

    pub fn close(&mut self) -> u64 {
        if let Some(mut file) = self.file.take() {
            let _ = file.seek(SeekFrom::Start(0));
            let _ = file.write_all(&wav_header(self.sr, self.ch, 16, self.data_bytes));
            let _ = file.flush();
        }
        self.data_bytes as u64
    }
}

impl Drop for WavWriter {
    fn drop(&mut self) {
        if self.file.is_some() {
            self.close();
        }
    }
}
