// SPDX-License-Identifier: GPL-3.0-or-later
//! Silent self-update for the Rust server (feature parity with the Python
//! `server/core/app/updater.py`).
//!
//! Uses the system `curl` (fallback `wget`) for HTTPS, `tar` on Linux for the
//! release tarball and `ShellExecuteW("runas")` on Windows for the silent Inno
//! Setup installer.  Status is mirrored to `update-status.json` next to
//! `state.json` so a client polling `/api/update/status` sees `done` after the
//! server process restarts.
use crate::config;
use serde_json::{json, Map, Value};
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

pub const REPO: &str = "freebsdmax/SDRScan";
pub const RELEASES_URL: &str =
    "https://api.github.com/repos/freebsdmax/SDRScan/releases?per_page=30";
const USER_AGENT: &str = "SDR-Scan-Server-Updater";
const LINUX_ASSET: &str = "sdrscan-server-linux.tar.gz";
const WINDOWS_ASSET: &str = "SDRScan-Server-Setup.exe";
const CHECKSUM_ASSET: &str = "SHA256-distrib.txt";
const MAX_DOWNLOAD_BYTES: u64 = 400 * 1024 * 1024;
const CHANNELS: [&str; 2] = ["stable", "beta"];

// ---------------------------------------------------------------------------
// versions
// ---------------------------------------------------------------------------
pub fn parse_version(text: &str) -> [u32; 4] {
    let raw = text.trim().trim_start_matches(['v', 'V']);
    let core = raw.split('-').next().unwrap_or(raw);
    let core = core.split('+').next().unwrap_or(core);
    let parts: Vec<&str> = core.split('.').collect();
    let mut out = [0u32; 4];
    for i in 0..3 {
        let chunk = parts.get(i).copied().unwrap_or("0");
        let digits: String = chunk.chars().take_while(|c| c.is_ascii_digit()).collect();
        out[i] = digits.parse::<u32>().unwrap_or(0);
        if i == 2 {
            let mut suffix = String::new();
            if chunk.len() > digits.len() {
                suffix = chunk[digits.len()..].to_string();
            } else if let Some(after) = raw.split_once('-').map(|(_, b)| b) {
                suffix = after.split('+').next().unwrap_or(after).to_string();
            }
            out[3] = if suffix.trim().is_empty() { 99 } else { suffix_rank(&suffix) };
        }
    }
    out
}

fn suffix_rank(text: &str) -> u32 {
    // Stable (no suffix) is 99 and ranks above same-version letter betas
    // (0.2.6 > 0.2.6f). Numeric suffixes stay below stable as well.
    for ch in text.chars() {
        if ch.is_ascii_alphabetic() {
            return (ch.to_ascii_lowercase() as u32 - 'a' as u32 + 1).clamp(1, 26);
        }
        if ch.is_ascii_digit() {
            return (ch as u32 - '0' as u32 + 1).clamp(1, 98);
        }
    }
    98
}

/// >0 when `a` is newer, <0 when `b` is newer, 0 when equal.
pub fn compare_versions(a: &str, b: &str) -> i32 {
    let pa = parse_version(a);
    let pb = parse_version(b);
    for i in 0..4 {
        if pa[i] != pb[i] {
            return if pa[i] > pb[i] { 1 } else { -1 };
        }
    }
    0
}

pub fn is_beta_version(text: &str) -> bool {
    let raw = text.trim().trim_start_matches(['v', 'V']);
    raw.chars().any(|c| c.is_alphabetic())
}

fn shorten(text: &str, limit: usize) -> String {
    let clean = text.replace("\r\n", "\n");
    let clean = clean.trim();
    if clean.chars().count() > limit {
        let cut: String = clean.chars().take(limit).collect();
        format!("{}…", cut.trim_end())
    } else {
        clean.to_string()
    }
}

fn unix_now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

// ---------------------------------------------------------------------------
// SHA-256 (streaming, std-only)
// ---------------------------------------------------------------------------
struct Sha256 {
    state: [u32; 8],
    buffer: [u8; 64],
    buffered: usize,
    length: u64,
}

impl Sha256 {
    fn new() -> Self {
        Sha256 {
            state: [
                0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c,
                0x1f83d9ab, 0x5be0cd19,
            ],
            buffer: [0u8; 64],
            buffered: 0,
            length: 0,
        }
    }

    fn update(&mut self, mut data: &[u8]) {
        self.length = self.length.wrapping_add(data.len() as u64);
        if self.buffered > 0 {
            let take = (64 - self.buffered).min(data.len());
            self.buffer[self.buffered..self.buffered + take].copy_from_slice(&data[..take]);
            self.buffered += take;
            data = &data[take..];
            if self.buffered == 64 {
                let block = self.buffer;
                self.compress(&block);
                self.buffered = 0;
            }
        }
        while data.len() >= 64 {
            let mut block = [0u8; 64];
            block.copy_from_slice(&data[..64]);
            self.compress(&block);
            data = &data[64..];
        }
        if !data.is_empty() {
            self.buffer[..data.len()].copy_from_slice(data);
            self.buffered = data.len();
        }
    }

    fn finalize(mut self) -> [u8; 32] {
        let bit_len = self.length.wrapping_mul(8);
        self.update(&[0x80]);
        if self.buffered > 56 {
            let zeros = [0u8; 64];
            self.update(&zeros[..64 - self.buffered]);
        }
        let zeros = [0u8; 64];
        if self.buffered < 56 {
            self.update(&zeros[..56 - self.buffered]);
        }
        self.update(&bit_len.to_be_bytes());
        if self.buffered > 0 {
            let mut block = [0u8; 64];
            block[..self.buffered].copy_from_slice(&self.buffer[..self.buffered]);
            self.compress(&block);
            self.buffered = 0;
        }
        let mut out = [0u8; 32];
        for (i, word) in self.state.iter().enumerate() {
            out[i * 4..i * 4 + 4].copy_from_slice(&word.to_be_bytes());
        }
        out
    }

    fn compress(&mut self, block: &[u8; 64]) {
        const K: [u32; 64] = [
            0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4,
            0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe,
            0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f,
            0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
            0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
            0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
            0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116,
            0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
            0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
            0xc67178f2,
        ];
        let mut w = [0u32; 64];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                block[i * 4],
                block[i * 4 + 1],
                block[i * 4 + 2],
                block[i * 4 + 3],
            ]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut h] = self.state;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let temp1 = h
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let temp2 = s0.wrapping_add(maj);
            h = g;
            g = f;
            f = e;
            e = d.wrapping_add(temp1);
            d = c;
            c = b;
            b = a;
            a = temp1.wrapping_add(temp2);
        }
        self.state[0] = self.state[0].wrapping_add(a);
        self.state[1] = self.state[1].wrapping_add(b);
        self.state[2] = self.state[2].wrapping_add(c);
        self.state[3] = self.state[3].wrapping_add(d);
        self.state[4] = self.state[4].wrapping_add(e);
        self.state[5] = self.state[5].wrapping_add(f);
        self.state[6] = self.state[6].wrapping_add(g);
        self.state[7] = self.state[7].wrapping_add(h);
    }
}

pub fn sha256_hex(data: &[u8]) -> String {
    let mut h = Sha256::new();
    h.update(data);
    hex(&h.finalize())
}

fn sha256_file(path: &Path) -> Result<String, String> {
    let mut file = File::open(path).map_err(|e| format!("Не вдалося відкрити файл: {e}"))?;
    let mut h = Sha256::new();
    let mut buf = [0u8; 65536];
    loop {
        let n = file
            .read(&mut buf)
            .map_err(|e| format!("Не вдалося прочитати файл: {e}"))?;
        if n == 0 {
            break;
        }
        h.update(&buf[..n]);
    }
    Ok(hex(&h.finalize()))
}

fn hex(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        out.push_str(&format!("{b:02x}"));
    }
    out
}

// ---------------------------------------------------------------------------
// HTTP via curl / wget
// ---------------------------------------------------------------------------
fn releases_url() -> String {
    match std::env::var("SDRSCAN_UPDATE_API_URL") {
        Ok(v) if !v.trim().is_empty() => v.trim().to_string(),
        _ => RELEASES_URL.to_string(),
    }
}

fn curl_bin() -> &'static str {
    "curl"
}

fn http_get_bytes(url: &str, timeout_s: u64) -> Result<Vec<u8>, String> {
    let mut errors: Vec<String> = Vec::new();
    let timeout = timeout_s.to_string();
    let output = Command::new(curl_bin())
        .args([
            "-fsSL",
            "--max-time",
            &timeout,
            "-H",
            &format!("User-Agent: {USER_AGENT}"),
            "-H",
            "Accept: application/vnd.github+json",
            url,
        ])
        .output();
    match output {
        Ok(out) if out.status.success() => return Ok(out.stdout),
        Ok(out) => {
            let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
            errors.push(if err.is_empty() {
                format!("curl exit {}", out.status.code().unwrap_or(-1))
            } else {
                err
            });
        }
        Err(e) => errors.push(format!("curl: {e}")),
    }
    // Fallback: wget (Linux systems without curl).
    match Command::new("wget")
        .args([
            "-qO-",
            &format!("--timeout={timeout_s}"),
            &format!("--header=User-Agent: {USER_AGENT}"),
            "--header=Accept: application/vnd.github+json",
            url,
        ])
        .output()
    {
        Ok(out) if out.status.success() => Ok(out.stdout),
        Ok(out) => {
            let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
            errors.push(if err.is_empty() {
                format!("wget exit {}", out.status.code().unwrap_or(-1))
            } else {
                err
            });
            Err(errors.join("; "))
        }
        Err(e) => {
            errors.push(format!("wget: {e}"));
            Err(errors.join("; "))
        }
    }
}

fn run_download(url: &str, dest: &Path, total_size: u64, progress: &mut dyn FnMut(u64, u64)) -> Result<(), String> {
    if let Some(parent) = dest.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let _ = fs::remove_file(dest);
    let dest_text = dest.to_string_lossy().to_string();
    let total_hint = if total_size > 0 {
        total_size.to_string()
    } else {
        String::new()
    };
    let mut last_error = String::new();
    // Try curl first, polling the output file for progress.
    let mut cmd = Command::new(curl_bin());
    cmd.args([
        "-fsSL",
        "--max-time",
        "600",
        "-H",
        &format!("User-Agent: {USER_AGENT}"),
        "-H",
        "Accept: application/octet-stream",
        "--output",
        &dest_text,
        url,
    ]);
    cmd.stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::piped());
    match cmd.spawn() {
        Ok(mut child) => {
            let started = Instant::now();
            let mut last_report = Instant::now() - Duration::from_secs(1);
            loop {
                match child.try_wait() {
                    Ok(Some(_status)) => break,
                    Ok(None) => {
                        if started.elapsed() > Duration::from_secs(600) {
                            let _ = child.kill();
                            let _ = child.wait();
                            last_error = "час очікування завантаження вичерпано".to_string();
                            break;
                        }
                        if last_report.elapsed() >= Duration::from_millis(150) {
                            last_report = Instant::now();
                            if let Ok(meta) = fs::metadata(dest) {
                                let done = meta.len();
                                if done > MAX_DOWNLOAD_BYTES {
                                    let _ = child.kill();
                                    let _ = child.wait();
                                    let _ = fs::remove_file(dest);
                                    return Err("Файл оновлення завеликий".into());
                                }
                                progress(done, total_size);
                            }
                        }
                        std::thread::sleep(Duration::from_millis(60));
                    }
                    Err(e) => {
                        last_error = format!("curl: {e}");
                        break;
                    }
                }
            }
            if last_error.is_empty() {
                match child.wait() {
                    Ok(status) if status.success() => {
                        if let Ok(meta) = fs::metadata(dest) {
                            if meta.len() > MAX_DOWNLOAD_BYTES {
                                let _ = fs::remove_file(dest);
                                return Err("Файл оновлення завеликий".into());
                            }
                            progress(meta.len(), total_size.max(meta.len()));
                        }
                        return Ok(());
                    }
                    Ok(status) => {
                        let mut stderr_text = String::new();
                        if let Some(mut err) = child.stderr.take() {
                            let mut buf = String::new();
                            let _ = err.read_to_string(&mut buf);
                            stderr_text = buf.trim().to_string();
                        }
                        last_error = if stderr_text.is_empty() {
                            format!("curl exit {}", status.code().unwrap_or(-1))
                        } else {
                            stderr_text
                        };
                    }
                    Err(e) => last_error = format!("curl: {e}"),
                }
            }
        }
        Err(e) => last_error = format!("curl: {e}"),
    }
    // Fallback: wget.
    let mut wget = Command::new("wget");
    wget.args([
        "-q",
        "--timeout=30",
        "--tries=2",
        "-O",
        &dest_text,
        &format!("--header=User-Agent: {USER_AGENT}"),
        url,
    ]);
    wget.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::piped());
    match wget.output() {
        Ok(out) if out.status.success() => {
            if let Ok(meta) = fs::metadata(dest) {
                if meta.len() > MAX_DOWNLOAD_BYTES {
                    let _ = fs::remove_file(dest);
                    return Err("Файл оновлення завеликий".into());
                }
                progress(meta.len(), total_hint.parse::<u64>().unwrap_or(meta.len()));
            }
            Ok(())
        }
        Ok(out) => {
            let _ = fs::remove_file(dest);
            let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
            Err(if !err.is_empty() {
                format!("Помилка завантаження оновлення: {err}")
            } else if !last_error.is_empty() {
                format!("Помилка завантаження оновлення: {last_error}")
            } else {
                format!("Помилка завантаження оновлення: wget exit {}", out.status.code().unwrap_or(-1))
            })
        }
        Err(e) => {
            let _ = fs::remove_file(dest);
            Err(format!(
                "Помилка завантаження оновлення: {}; wget: {e}",
                if last_error.is_empty() { "curl недоступний" } else { &last_error }
            ))
        }
    }
}

// ---------------------------------------------------------------------------
// release selection
// ---------------------------------------------------------------------------
fn str_field<'a>(value: &'a Value, key: &str) -> &'a str {
    value.get(key).and_then(|v| v.as_str()).unwrap_or("")
}

fn bool_field(value: &Value, key: &str) -> bool {
    value.get(key).and_then(|v| v.as_bool()).unwrap_or(false)
}

fn find_asset<'a>(release: &'a Value, asset_name: &str) -> Option<&'a Value> {
    release.get("assets")?.as_array()?.iter().find(|asset| {
        str_field(asset, "name").eq_ignore_ascii_case(asset_name)
    })
}

fn select_channel(
    releases: &[Value],
    channel: &str,
    current: &str,
    asset_name: &str,
) -> Value {
    let mut candidates: Vec<(&Value, String, bool)> = Vec::new();
    for release in releases {
        if bool_field(release, "draft") {
            continue;
        }
        let version = str_field(release, "tag_name")
            .trim()
            .trim_start_matches(['v', 'V'])
            .to_string();
        if version.is_empty() {
            continue;
        }
        let beta = bool_field(release, "prerelease") || is_beta_version(&version);
        if channel == "stable" && beta {
            continue;
        }
        candidates.push((release, version, beta));
    }
    if candidates.is_empty() {
        return json!({
            "channel": channel,
            "available": false,
            "reinstall": false,
            "reason": "no_releases",
            "version": Value::Null,
        });
    }
    let mut best = 0usize;
    for i in 1..candidates.len() {
        if compare_versions(&candidates[i].1, &candidates[best].1) > 0 {
            best = i;
        }
    }
    let (release, version, beta) = candidates[best].clone();
    let tag = str_field(release, "tag_name").to_string();
    let page = str_field(release, "html_url").to_string();
    let asset = find_asset(release, asset_name);
    let checksum_asset = find_asset(release, CHECKSUM_ASSET);
    let download = asset
        .map(|a| str_field(a, "browser_download_url").to_string())
        .unwrap_or_default();
    let checksum_url = checksum_asset
        .map(|a| str_field(a, "browser_download_url").to_string())
        .unwrap_or_default();
    let asset_size = asset
        .and_then(|a| a.get("size"))
        .and_then(|v| v.as_u64())
        .unwrap_or(0);
    let mut available = false;
    let mut reinstall = false;
    let mut reason = "";
    let cmp = compare_versions(&version, current);
    if cmp < 0 {
        reason = "up_to_date";
    } else if cmp == 0 {
        // Same version as the installed server: allow reinstalling it on top
        // when the release has the asset.
        reason = "up_to_date";
        reinstall = !download.is_empty();
    } else if download.is_empty() {
        reason = "no_asset";
    } else {
        available = true;
    }
    json!({
        "channel": channel,
        "available": available,
        "reinstall": reinstall,
        "version": version,
        "tag": tag,
        "prerelease": beta,
        "page": page,
        "published_at": str_field(release, "published_at"),
        "notes": shorten(str_field(release, "body"), 1400),
        "asset_name": asset_name,
        "download": download,
        "asset_size": asset_size,
        "checksum_url": checksum_url,
        "reason": reason,
    })
}

fn fetch_releases() -> Result<Vec<Value>, String> {
    let bytes = http_get_bytes(&releases_url(), 8).map_err(|e| {
        format!("Не вдалося перевірити оновлення на GitHub: {e}")
    })?;
    let value: Value = serde_json::from_slice(&bytes)
        .map_err(|e| format!("Некоректна відповідь GitHub Releases: {e}"))?;
    let array = value
        .as_array()
        .ok_or_else(|| "Некоректна відповідь GitHub Releases".to_string())?;
    Ok(array
        .iter()
        .filter(|item| item.is_object())
        .cloned()
        .collect())
}

fn expected_checksum(checksum_url: &str, asset_name: &str) -> Option<String> {
    if checksum_url.trim().is_empty() {
        return None;
    }
    let bytes = http_get_bytes(checksum_url, 8).ok()?;
    let text = String::from_utf8_lossy(&bytes);
    let target = asset_name.to_ascii_lowercase();
    for line in text.lines() {
        let mut parts = line.split_whitespace();
        let digest = match parts.next() {
            Some(d) if d.len() == 64 && d.chars().all(|c| c.is_ascii_hexdigit()) => d,
            _ => continue,
        };
        let path = parts.collect::<Vec<_>>().join(" ");
        let normalized = path.trim().trim_start_matches('*').replace('\\', "/").to_ascii_lowercase();
        if normalized == target || normalized.ends_with(&format!("/{target}")) {
            return Some(digest.to_ascii_lowercase());
        }
    }
    None
}

// ---------------------------------------------------------------------------
// filesystem apply (Linux tarball)
// ---------------------------------------------------------------------------
fn validate_tar(archive: &Path) -> Result<String, String> {
    let out = Command::new("tar")
        .arg("-tzf")
        .arg(archive)
        .output()
        .map_err(|e| format!("Не вдалося запустити tar: {e}"))?;
    if !out.status.success() {
        return Err(format!(
            "Не вдалося прочитати архів оновлення: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        ));
    }
    let listing = String::from_utf8_lossy(&out.stdout);
    let mut top: Option<String> = None;
    for line in listing.lines() {
        let name = line.trim();
        if name.is_empty() {
            continue;
        }
        let normalized = name.replace('\\', "/");
        if normalized.starts_with('/')
            || normalized.split('/').any(|part| part == "..")
        {
            return Err(format!("Небезпечний шлях в архіві оновлення: {name:?}"));
        }
        let first = normalized.split('/').next().unwrap_or("").to_string();
        if first.is_empty() {
            continue;
        }
        match &top {
            None => top = Some(first),
            Some(existing) if *existing != first => {
                return Err("Некоректна структура архіву оновлення".into());
            }
            _ => {}
        }
    }
    top.ok_or_else(|| "Порожній архів оновлення".to_string())
}

fn atomic_copy_file(source: &Path, target: &Path) -> Result<(), String> {
    if let Some(parent) = target.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("Не вдалося створити теку: {e}"))?;
    }
    let name = target
        .file_name()
        .map(|n| n.to_string_lossy().to_string())
        .unwrap_or_else(|| "file".into());
    let tmp = target.with_file_name(format!("{name}.update-tmp"));
    fs::copy(source, &tmp)
        .map(|_| ())
        .map_err(|e| format!("Не вдалося скопіювати {}: {e}", source.display()))?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if let Ok(meta) = fs::metadata(source) {
            let mode = meta.permissions().mode();
            let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(mode));
        }
    }
    match fs::rename(&tmp, target) {
        Ok(()) => Ok(()),
        Err(_) => {
            let _ = fs::remove_file(target);
            fs::rename(&tmp, target)
                .map_err(|e| format!("Не вдалося замінити {}: {e}", target.display()))
        }
    }
}

fn copy_tree(src: &Path, dst: &Path, top: bool) -> Result<usize, String> {
    let mut copied = 0usize;
    let entries = fs::read_dir(src).map_err(|e| format!("Не вдалося прочитати {}: {e}", src.display()))?;
    for entry in entries {
        let entry = entry.map_err(|e| format!("Помилка читання теки: {e}"))?;
        let name = entry.file_name();
        let name_str = name.to_string_lossy();
        if top
            && matches!(
                name_str.as_ref(),
                "config.json" | ".venv" | "data" | ".update" | "update-cache"
            )
        {
            continue;
        }
        let source = entry.path();
        let meta = fs::symlink_metadata(&source)
            .map_err(|e| format!("Не вдалося прочитати {}: {e}", source.display()))?;
        if meta.file_type().is_symlink() {
            continue;
        }
        let target = dst.join(&name);
        if meta.is_dir() {
            fs::create_dir_all(&target)
                .map_err(|e| format!("Не вдалося створити {}: {e}", target.display()))?;
            copied += copy_tree(&source, &target, false)?;
        } else if meta.is_file() {
            atomic_copy_file(&source, &target)?;
            copied += 1;
        }
    }
    Ok(copied)
}

fn apply_linux_tarball(
    archive: &Path,
    install_root: &Path,
    progress: &mut dyn FnMut(&str, i64),
) -> Result<usize, String> {
    let top = validate_tar(archive)?;
    let work = install_root
        .join(".update")
        .join(format!("extract-rust-{}-{}", std::process::id(), unix_now() as u64));
    let _ = fs::remove_dir_all(&work);
    fs::create_dir_all(&work).map_err(|e| format!("Не вдалося створити теку розпакування: {e}"))?;
    progress("Розпакування архіву…", 55);
    let status = Command::new("tar")
        .arg("-xzf")
        .arg(archive)
        .arg("-C")
        .arg(&work)
        .status()
        .map_err(|e| format!("Не вдалося запустити tar: {e}"))?;
    if !status.success() {
        let _ = fs::remove_dir_all(&work);
        return Err("Не вдалося розпакувати оновлення".into());
    }
    let extracted = work.join(&top);
    if !extracted.join("core").join("app").join("main.py").is_file() {
        let _ = fs::remove_dir_all(&work);
        return Err("Архів оновлення не містить ядра сервера".into());
    }
    progress("Копіювання файлів…", 70);
    let result = copy_tree(&extracted, install_root, true);
    let _ = fs::remove_dir_all(&work);
    let total = result?;
    progress("Копіювання файлів…", 95);
    Ok(total)
}

// ---------------------------------------------------------------------------
// restart helpers
// ---------------------------------------------------------------------------
fn write_restart_flag(state_dir: &Path, version: &str) {
    let _ = fs::create_dir_all(state_dir);
    let payload = json!({"version": version, "pid": std::process::id()}).to_string();
    let _ = fs::write(state_dir.join("update-restart.flag"), payload);
}

#[cfg(windows)]
fn launch_windows_installer(installer: &Path) -> Result<(), String> {
    use std::ffi::c_void;
    use std::os::windows::ffi::OsStrExt;
    #[link(name = "shell32")]
    extern "system" {
        fn ShellExecuteW(
            hwnd: *mut c_void,
            operation: *const u16,
            file: *const u16,
            parameters: *const u16,
            directory: *const u16,
            show_cmd: i32,
        ) -> *mut c_void;
    }
    fn wide(text: &str) -> Vec<u16> {
        std::ffi::OsStr::new(text).encode_wide().chain(Some(0)).collect()
    }
    let args = "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /CLOSEAPPLICATIONS /FORCECLOSEAPPLICATIONS /UPDATE=1 /MERGETASKS=\"!sdrplay,!desktopicon\"";
    let op = wide("runas");
    let file = wide(&installer.to_string_lossy());
    let params = wide(args);
    let dir = wide(
        &installer
            .parent()
            .map(|p| p.to_string_lossy().to_string())
            .unwrap_or_default(),
    );
    let result = unsafe {
        ShellExecuteW(
            std::ptr::null_mut(),
            op.as_ptr(),
            file.as_ptr(),
            params.as_ptr(),
            dir.as_ptr(),
            0,
        )
    };
    if (result as isize) <= 32 {
        return Err(
            "Не вдалося запустити інсталятор оновлення (можливо, скасовано запит адміністратора)"
                .into(),
        );
    }
    Ok(())
}

#[cfg(not(windows))]
fn launch_windows_installer(_installer: &Path) -> Result<(), String> {
    Err("Інсталятор Windows недоступний на цій платформі".into())
}

fn schedule_exit(code: i32, delay: Duration) {
    std::thread::spawn(move || {
        std::thread::sleep(delay);
        std::process::exit(code);
    });
}

// ---------------------------------------------------------------------------
// Updater
// ---------------------------------------------------------------------------
fn detect_mode(install_root: &Path) -> (String, String) {
    let force = std::env::var("SDRSCAN_UPDATE_FORCE_MODE")
        .unwrap_or_default()
        .trim()
        .to_lowercase();
    if force == "tarball" || force == "installer" {
        return (force, String::new());
    }
    if force == "unsupported" {
        return ("unsupported".into(), "Оновлення сервера недоступне на цій платформі".into());
    }
    if cfg!(windows) {
        if install_root.join("SdrScanServerGui.exe").is_file() {
            ("installer".into(), String::new())
        } else {
            (
                "unsupported".into(),
                "Оновлення сервера доступне для встановленої версії (інсталятор)".into(),
            )
        }
    } else if install_root.join("core").join("app").join("main.py").is_file() {
        ("tarball".into(), String::new())
    } else {
        (
            "unsupported".into(),
            "Не знайдено теку встановлення сервера".into(),
        )
    }
}

pub struct Updater {
    install_root: PathBuf,
    state_dir: PathBuf,
    cache_dir: PathBuf,
    status_path: PathBuf,
    current: String,
    mode: String,
    reason: String,
    asset: String,
    status: Mutex<Value>,
    busy: AtomicBool,
}

impl Updater {
    pub fn new(cfg: &config::Config, current: &str) -> Self {
        let install_root = match std::env::var("SDRSCAN_UPDATE_INSTALL_ROOT") {
            Ok(v) if !v.trim().is_empty() => PathBuf::from(v.trim()),
            _ => std::env::current_exe()
                .ok()
                .and_then(|p| p.parent().map(|d| d.to_path_buf()))
                .unwrap_or_else(|| PathBuf::from(".")),
        };
        let state_dir = cfg
            .state_path
            .parent()
            .map(|p| p.to_path_buf())
            .unwrap_or_else(|| cfg.base_dir.clone());
        Self::from_paths(current, install_root, state_dir)
    }

    fn from_paths(current: &str, install_root: PathBuf, state_dir: PathBuf) -> Self {
        let status_path = state_dir.join("update-status.json");
        let (mode, reason) = detect_mode(&install_root);
        let asset = if mode == "installer" || (mode != "tarball" && cfg!(windows)) {
            WINDOWS_ASSET.to_string()
        } else {
            LINUX_ASSET.to_string()
        };
        let loaded: Option<Value> = fs::read_to_string(&status_path)
            .ok()
            .and_then(|text| serde_json::from_str(&text).ok());
        let mut status = loaded.unwrap_or_else(|| {
            json!({
                "state": "idle",
                "progress": 0,
                "message": "",
                "version": Value::Null,
                "channel": Value::Null,
                "from_version": current,
                "error": "",
                "updated_at": unix_now(),
            })
        });
        if !status.is_object() {
            status = json!({
                "state": "idle", "progress": 0, "message": "",
                "version": Value::Null, "channel": Value::Null,
                "from_version": current, "error": "", "updated_at": unix_now(),
            });
        }
        let state = status.get("state").and_then(|v| v.as_str()).unwrap_or("idle").to_string();
        let version = status.get("version").and_then(|v| v.as_str()).unwrap_or("").to_string();
        if state == "restarting" {
            if !version.is_empty() && version == current {
                if let Some(obj) = status.as_object_mut() {
                    obj.insert("state".into(), json!("done"));
                    obj.insert("progress".into(), json!(100));
                    obj.insert("message".into(), json!(format!("Сервер оновлено до {current}")));
                }
            } else {
                let failed = version.clone();
                let channel = status.get("channel").cloned().unwrap_or(Value::Null);
                let err = format!("Оновлення до {failed} не відбулося — запущено {current}");
                status = json!({
                    "state": "error",
                    "progress": 0,
                    "message": format!("Оновлення до {failed} не відбулося"),
                    "version": if failed.is_empty() { Value::Null } else { json!(failed) },
                    "channel": channel,
                    "from_version": current,
                    "error": err,
                    "updated_at": unix_now(),
                });
            }
        } else if matches!(state.as_str(), "checking" | "downloading" | "verifying" | "applying") {
            if let Some(obj) = status.as_object_mut() {
                obj.insert("state".into(), json!("error"));
                obj.insert("error".into(), json!("Оновлення було перервано перезапуском сервера"));
                obj.insert("message".into(), json!("Оновлення перервано"));
            }
        }
        let updater = Updater {
            install_root,
            state_dir,
            cache_dir: PathBuf::new(),
            status_path,
            current: current.to_string(),
            mode,
            reason,
            asset,
            status: Mutex::new(status),
            busy: AtomicBool::new(false),
        };
        let mut updater = updater;
        updater.cache_dir = updater.state_dir.join("update-cache");
        updater.save_status();
        updater
    }

    fn save_status(&self) {
        let Ok(text) = serde_json::to_string(&*self.status.lock().unwrap_or_else(|e| e.into_inner())) else {
            return;
        };
        if let Some(parent) = self.status_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let tmp = self.status_path.with_extension("json.tmp");
        if fs::write(&tmp, text.as_bytes()).is_ok() {
            if fs::rename(&tmp, &self.status_path).is_err() {
                let _ = fs::remove_file(&self.status_path);
                let _ = fs::rename(&tmp, &self.status_path);
            }
        }
    }

    fn set_status(&self, changes: &[(&str, Value)]) -> Value {
        let mut guard = self.status.lock().unwrap_or_else(|e| e.into_inner());
        if !guard.is_object() {
            *guard = json!({});
        }
        if let Some(obj) = guard.as_object_mut() {
            for (key, value) in changes {
                obj.insert((*key).to_string(), value.clone());
            }
            obj.insert("updated_at".into(), json!(unix_now()));
        }
        let copy = guard.clone();
        drop(guard);
        self.save_status();
        copy
    }

    pub fn get_status(&self) -> Value {
        self.status.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    fn can_update(&self) -> bool {
        self.mode == "tarball" || self.mode == "installer"
    }

    pub fn context_info(&self) -> Value {
        json!({
            "can_update": self.can_update(),
            "mode": self.mode.clone(),
            "reason": self.reason.clone(),
            "asset": self.asset.clone(),
            "platform": if cfg!(windows) { "windows" } else { "linux" },
        })
    }

    pub fn check(&self) -> Result<Value, String> {
        let releases = fetch_releases()?;
        let mut channels = Map::new();
        for channel in CHANNELS {
            channels.insert(
                channel.to_string(),
                select_channel(&releases, channel, &self.current, &self.asset),
            );
        }
        Ok(json!({
            "current": self.current.clone(),
            "platform": if cfg!(windows) { "windows" } else { "linux" },
            "asset": self.asset.clone(),
            "can_update": self.can_update(),
            "mode": self.mode.clone(),
            "reason": self.reason.clone(),
            "channels": Value::Object(channels),
        }))
    }

    pub fn start(self: &Arc<Self>, channel: &str, expected_version: Option<String>) -> Result<Value, String> {
        if !CHANNELS.contains(&channel) {
            return Err("Невідомий канал оновлення".into());
        }
        if !self.can_update() {
            return Err(if self.reason.is_empty() {
                "Оновлення сервера недоступне".into()
            } else {
                self.reason.clone()
            });
        }
        if self.busy.swap(true, Ordering::SeqCst) {
            return Err("Оновлення вже виконується".into());
        }
        let state = self.get_status();
        if let Some(s) = state.get("state").and_then(|v| v.as_str()) {
            if matches!(s, "checking" | "downloading" | "verifying" | "applying" | "restarting") {
                self.busy.store(false, Ordering::SeqCst);
                return Err("Оновлення вже виконується".into());
            }
        }
        let status = self.set_status(&[
            ("state", json!("checking")),
            ("progress", json!(0)),
            ("message", json!("Перевірка оновлень…")),
            ("error", json!("")),
            ("channel", json!(channel)),
            ("version", json!(expected_version)),
            ("from_version", json!(self.current)),
        ]);
        let this = self.clone();
        let channel = channel.to_string();
        std::thread::spawn(move || {
            this.worker(channel, expected_version);
            this.busy.store(false, Ordering::SeqCst);
        });
        Ok(status)
    }

    fn worker(&self, channel: String, expected_version: Option<String>) {
        if let Err(err) = self.worker_inner(&channel, expected_version.as_deref()) {
            self.set_status(&[
                ("state", json!("error")),
                ("progress", json!(0)),
                ("error", json!(err)),
                ("message", json!(format!("Помилка оновлення: {err}"))),
            ]);
        }
    }

    fn worker_inner(&self, channel: &str, expected_version: Option<&str>) -> Result<(), String> {
        let info = self.check()?;
        if !info.get("can_update").and_then(|v| v.as_bool()).unwrap_or(false) {
            return Err(info
                .get("reason")
                .and_then(|v| v.as_str())
                .filter(|s| !s.is_empty())
                .unwrap_or("Оновлення сервера недоступне")
                .to_string());
        }
        let release = info
            .get("channels")
            .and_then(|c| c.get(channel))
            .cloned()
            .unwrap_or(Value::Null);
        if !release.get("available").and_then(|v| v.as_bool()).unwrap_or(false)
            && !release.get("reinstall").and_then(|v| v.as_bool()).unwrap_or(false)
        {
            return Err("Немає новішої або поточної версії для вибраного каналу".into());
        }
        let version = str_field(&release, "version").to_string();
        let tag = str_field(&release, "tag");
        if let Some(expected) = expected_version {
            if expected != version && expected != tag {
                return Err(format!(
                    "На сервері доступна інша версія ({version}); оновіть список і спробуйте ще раз"
                ));
            }
        }
        let asset_name = {
            let from_release = str_field(&release, "asset_name");
            if from_release.is_empty() {
                self.asset.clone()
            } else {
                from_release.to_string()
            }
        };
        let download = str_field(&release, "download").to_string();
        let checksum_url = str_field(&release, "checksum_url").to_string();
        let asset_size = release.get("asset_size").and_then(|v| v.as_u64()).unwrap_or(0);
        let _ = fs::create_dir_all(&self.cache_dir);
        let target = self.cache_dir.join(&asset_name);
        self.set_status(&[
            ("state", json!("downloading")),
            ("version", json!(version)),
            ("progress", json!(0)),
            ("message", json!(format!("Завантаження {asset_name}…"))),
        ]);
        let mut on_progress = |done: u64, total: u64| {
            let pct = if total > 0 {
                ((done as u128 * 95) / total as u128).min(95) as i64
            } else {
                ((done / (256 * 1024)) as i64).clamp(0, 50)
            };
            self.set_status(&[
                ("state", json!("downloading")),
                ("progress", json!(pct)),
                ("message", json!(format!("Завантаження {asset_name}… {} КБ", done / 1024))),
            ]);
        };
        run_download(&download, &target, asset_size, &mut on_progress)?;
        self.set_status(&[
            ("state", json!("verifying")),
            ("progress", json!(96)),
            ("message", json!("Перевірка цілісності…")),
        ]);
        if let Some(expected) = expected_checksum(&checksum_url, &asset_name) {
            let actual = sha256_file(&target)?;
            if !actual.eq_ignore_ascii_case(&expected) {
                let _ = fs::remove_file(&target);
                return Err("Контрольна сума завантаженого файлу не збігається".into());
            }
        }
        match self.mode.as_str() {
            "installer" => {
                self.set_status(&[
                    ("state", json!("applying")),
                    ("version", json!(version)),
                    ("progress", json!(100)),
                    ("message", json!("Запуск інсталятора оновлення…")),
                ]);
                let dry = std::env::var("SDRSCAN_UPDATE_DRY_RUN").unwrap_or_default() == "1";
                if !dry {
                    launch_windows_installer(&target)?;
                }
                if dry
                    || std::env::var("SDRSCAN_UPDATE_SKIP_RESTART").unwrap_or_default() == "1"
                {
                    self.set_status(&[
                        ("state", json!("done")),
                        ("progress", json!(100)),
                        ("message", json!(format!("Сервер оновлено до {version}"))),
                    ]);
                    return Ok(());
                }
                self.set_status(&[
                    ("state", json!("restarting")),
                    ("progress", json!(100)),
                    ("message", json!("Інсталятор оновлює сервер…")),
                ]);
                schedule_exit(0, Duration::from_millis(1200));
                Ok(())
            }
            "tarball" => {
                self.set_status(&[
                    ("state", json!("applying")),
                    ("version", json!(version)),
                    ("progress", json!(50)),
                    ("message", json!("Встановлення оновлення…")),
                ]);
                let mut apply_progress = |message: &str, pct: i64| {
                    self.set_status(&[
                        ("state", json!("applying")),
                        ("version", json!(version)),
                        ("progress", json!(pct.clamp(0, 99))),
                        ("message", json!(message)),
                    ]);
                };
                let copied = apply_linux_tarball(&target, &self.install_root, &mut apply_progress)?;
                if copied == 0 {
                    return Err("Архів оновлення не містить файлів для встановлення".into());
                }
                self.schedule_posix_restart(&version)?;
                Ok(())
            }
            _ => Err("Оновлення сервера недоступне на цій платформі".into()),
        }
    }

    fn schedule_posix_restart(&self, version: &str) -> Result<(), String> {
        if std::env::var("SDRSCAN_UPDATE_SKIP_RESTART").unwrap_or_default() == "1"
            || std::env::var("SDRSCAN_UPDATE_DRY_RUN").unwrap_or_default() == "1"
        {
            self.set_status(&[
                ("state", json!("done")),
                ("progress", json!(100)),
                ("message", json!(format!("Сервер оновлено до {version}"))),
            ]);
            return Ok(());
        }
        write_restart_flag(&self.state_dir, version);
        self.set_status(&[
            ("state", json!("restarting")),
            ("progress", json!(100)),
            ("message", json!(format!("Перезапуск сервера {version}…"))),
        ]);
        if std::env::var("SDRSCAN_GUI_MANAGED").unwrap_or_default() == "1" {
            schedule_exit(0, Duration::from_secs(1));
            return Ok(());
        }
        if std::env::var("INVOCATION_ID").is_ok() {
            schedule_exit(1, Duration::from_millis(800));
            return Ok(());
        }
        #[cfg(not(windows))]
        {
            use std::os::unix::process::CommandExt;
            let exe = std::env::current_exe().map_err(|e| format!("Немає шляху exe: {e}"))?;
            let update_dir = self.install_root.join(".update");
            fs::create_dir_all(&update_dir)
                .map_err(|e| format!("Не вдалося створити .update: {e}"))?;
            let helper = update_dir.join("restart-rust.sh");
            let script = "#!/bin/sh\npid=\"$1\"; shift\nwhile kill -0 \"$pid\" 2>/dev/null; do sleep 0.2; done\nexec \"$@\"\n";
            fs::write(&helper, script)
                .map_err(|e| format!("Не вдалося записати restart helper: {e}"))?;
            let log = File::create(update_dir.join("update.log"))
                .map_err(|e| format!("Не вдалося відкрити update.log: {e}"))?;
            let log_err = log
                .try_clone()
                .map_err(|e| format!("Не вдалося відкрити update.log: {e}"))?;
            let mut cmd = Command::new("sh");
            cmd.arg(&helper)
                .arg(std::process::id().to_string())
                .arg(&exe);
            for arg in std::env::args_os().skip(1) {
                cmd.arg(arg);
            }
            cmd.stdin(Stdio::null())
                .stdout(Stdio::from(log))
                .stderr(Stdio::from(log_err))
                .process_group(0);
            cmd.spawn()
                .map_err(|e| format!("Не вдалося підготувати перезапуск сервера: {e}"))?;
        }
        schedule_exit(0, Duration::from_millis(1200));
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sha256_known_vectors() {
        assert_eq!(
            sha256_hex(b""),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        assert_eq!(
            sha256_hex(b"abc"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        assert_eq!(
            sha256_hex(b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"),
            "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"
        );
    }

    #[test]
    fn version_comparison_matches_python() {
        assert!(compare_versions("0.2.5f", "0.2.5e") > 0);
        assert!(compare_versions("0.2.6", "0.2.5e") > 0);
        assert!(compare_versions("0.2.5", "0.2.5e") > 0);
        assert!(compare_versions("0.2.5e", "0.2.5") < 0);
        assert!(compare_versions("0.2.6", "0.2.6f") > 0);
        assert!(compare_versions("0.2.6f", "0.2.6") < 0);
        assert!(compare_versions("0.2.6f", "0.2.6a") > 0);
        assert!(compare_versions("0.2.7a", "0.2.6") > 0);
        assert_eq!(compare_versions("v0.2.5e", "0.2.5E"), 0);
        assert!(is_beta_version("0.2.6a"));
        assert!(!is_beta_version("0.2.6"));
    }

    #[test]
    fn channel_selection_stable_beta() {
        let releases = vec![
            json!({"tag_name":"v0.2.7a","prerelease":true,"draft":false,"assets":[
                {"name":LINUX_ASSET,"browser_download_url":"https://x/0.2.7a/a"},
                {"name":CHECKSUM_ASSET,"browser_download_url":"https://x/0.2.7a/sha"}
            ]}),
            json!({"tag_name":"v0.2.6","prerelease":false,"draft":false,"assets":[
                {"name":LINUX_ASSET,"browser_download_url":"https://x/0.2.6/a"},
                {"name":CHECKSUM_ASSET,"browser_download_url":"https://x/0.2.6/sha"}
            ]}),
        ];
        let stable = select_channel(&releases, "stable", "0.2.5e", LINUX_ASSET);
        assert_eq!(str_field(&stable, "version"), "0.2.6");
        assert_eq!(stable["available"], json!(true));
        let beta = select_channel(&releases, "beta", "0.2.5e", LINUX_ASSET);
        assert_eq!(str_field(&beta, "version"), "0.2.7a");
        assert_eq!(beta["available"], json!(true));
        let up = select_channel(&releases, "beta", "0.2.7a", LINUX_ASSET);
        assert_eq!(up["available"], json!(false));
        assert_eq!(str_field(&up, "reason"), "up_to_date");
        assert_eq!(up["reinstall"], json!(true));
        let older = select_channel(&releases, "stable", "0.2.7a", LINUX_ASSET);
        assert_eq!(older["available"], json!(false));
        assert_eq!(older["reinstall"], json!(false));
        assert_eq!(str_field(&older, "reason"), "up_to_date");
        let none = select_channel(&releases, "stable", "0.2.6", "missing.bin");
        assert_eq!(none["reason"], "up_to_date");
        assert_eq!(none["reinstall"], json!(false));
    }

    #[test]
    fn no_releases_reason() {
        let entry = select_channel(&[], "stable", "0.2.6", LINUX_ASSET);
        assert_eq!(entry["reason"], "no_releases");
        assert_eq!(entry["available"], json!(false));
    }

    #[test]
    fn end_to_end_tarball_update_over_http() {
        use std::io::{Read, Write};
        use std::net::TcpListener;
        use std::sync::atomic::AtomicBool;

        let unique = format!("{}-{}", std::process::id(), unix_now() as u64);
        let base = std::env::temp_dir().join(format!("sdrscan-rust-updater-test-{unique}"));
        let install_root = base.join("sdrscan-server-linux");
        let state_dir = base.join("state");
        let work_src = base.join("src");
        let archive = base.join("asset.tar.gz");
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(install_root.join("core").join("app")).unwrap();
        fs::create_dir_all(install_root.join(".venv")).unwrap();
        fs::write(install_root.join("core").join("app").join("main.py"), "old").unwrap();
        fs::write(install_root.join("config.json"), "{\"user\": true}").unwrap();
        fs::write(install_root.join(".venv").join("marker"), "keep").unwrap();
        let top = work_src.join("sdrscan-server-linux");
        fs::create_dir_all(top.join("core").join("app")).unwrap();
        fs::create_dir_all(top.join("linux")).unwrap();
        fs::write(top.join("config.json"), "{\"default\": true}").unwrap();
        fs::write(top.join("core").join("app").join("main.py"), "new core").unwrap();
        fs::write(top.join("core").join("app").join("marker.txt"), "new marker").unwrap();
        fs::write(top.join("linux").join("run.sh"), "#!/bin/sh\necho new\n").unwrap();
        let tar_status = Command::new("tar")
            .args(["-czf"])
            .arg(&archive)
            .arg("-C")
            .arg(&work_src)
            .arg("sdrscan-server-linux")
            .status()
            .expect("tar available");
        assert!(tar_status.success(), "tar failed");
        let asset_bytes = fs::read(&archive).unwrap();
        let sha = sha256_hex(&asset_bytes);

        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let base_url = format!("http://127.0.0.1:{port}");
        let releases = json!([{
            "tag_name": "v0.9.9a",
            "prerelease": true,
            "draft": false,
            "html_url": "https://example.test/v0.9.9a",
            "body": "beta notes",
            "published_at": "2026-12-27T00:00:00Z",
            "assets": [
                {"name": LINUX_ASSET, "browser_download_url": format!("{base_url}/asset.tar.gz"), "size": asset_bytes.len()},
                {"name": CHECKSUM_ASSET, "browser_download_url": format!("{base_url}/sha.txt"), "size": 100}
            ]
        }])
        .to_string();
        let checksum_text = format!("{sha}  Сервер/Linux/{LINUX_ASSET}\n");
        let releases_for_server = releases.clone();
        let asset_for_server = asset_bytes.clone();
        let checksum_for_server = checksum_text.clone();
        let stop = Arc::new(AtomicBool::new(false));
        let stop_thread = stop.clone();
        let server = std::thread::spawn(move || {
            listener.set_nonblocking(true).unwrap();
            while !stop_thread.load(Ordering::SeqCst) {
                match listener.accept() {
                    Ok((mut stream, _)) => {
                        let mut buf = [0u8; 4096];
                        let n = stream.read(&mut buf).unwrap_or(0);
                        let req = String::from_utf8_lossy(&buf[..n]);
                        let path = req
                            .lines()
                            .next()
                            .and_then(|line| line.split_whitespace().nth(1))
                            .unwrap_or("/");
                        let body = match path {
                            "/releases" => releases_for_server.as_bytes().to_vec(),
                            "/asset.tar.gz" => asset_for_server.clone(),
                            "/sha.txt" => checksum_for_server.as_bytes().to_vec(),
                            _ => b"{\"detail\":\"not found\"}".to_vec(),
                        };
                        let header = format!(
                            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                            body.len()
                        );
                        let _ = stream.write_all(header.as_bytes());
                        let _ = stream.write_all(&body);
                        let _ = stream.flush();
                    }
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                        std::thread::sleep(Duration::from_millis(10));
                    }
                    Err(_) => break,
                }
            }
        });

        std::env::set_var("SDRSCAN_UPDATE_API_URL", format!("{base_url}/releases"));
        std::env::set_var("SDRSCAN_UPDATE_FORCE_MODE", "tarball");
        std::env::set_var("SDRSCAN_UPDATE_SKIP_RESTART", "1");
        std::env::remove_var("SDRSCAN_UPDATE_DRY_RUN");
        let updater = Arc::new(Updater::from_paths(
            "0.2.6a",
            install_root.clone(),
            state_dir.clone(),
        ));
        let info = updater.check().expect("check");
        assert_eq!(info["can_update"], json!(true));
        assert_eq!(info["mode"], json!("tarball"));
        assert_eq!(info["channels"]["beta"]["version"], json!("0.9.9a"));
        assert_eq!(info["channels"]["beta"]["available"], json!(true));
        assert_eq!(info["channels"]["stable"]["available"], json!(false));
        let status = updater
            .start("beta", Some("0.9.9a".to_string()))
            .expect("start");
        assert_eq!(status["state"], json!("checking"));
        let mut final_status = updater.get_status();
        let deadline = Instant::now() + Duration::from_secs(15);
        while Instant::now() < deadline {
            final_status = updater.get_status();
            let state = final_status["state"].as_str().unwrap_or("");
            if state == "done" || state == "error" {
                break;
            }
            std::thread::sleep(Duration::from_millis(60));
        }
        assert_eq!(final_status["state"], json!("done"), "{final_status}");
        assert_eq!(final_status["version"], json!("0.9.9a"));
        assert_eq!(final_status["progress"], json!(100));
        assert_eq!(
            fs::read_to_string(install_root.join("core").join("app").join("main.py")).unwrap(),
            "new core"
        );
        assert_eq!(
            fs::read_to_string(install_root.join("core").join("app").join("marker.txt")).unwrap(),
            "new marker"
        );
        assert_eq!(
            fs::read_to_string(install_root.join("config.json")).unwrap(),
            "{\"user\": true}"
        );
        assert_eq!(
            fs::read_to_string(install_root.join(".venv").join("marker")).unwrap(),
            "keep"
        );
        // A new process reports done after restart when VERSION matches.
        let restarted = Arc::new(Updater::from_paths(
            "0.9.9a",
            install_root.clone(),
            state_dir.clone(),
        ));
        assert_eq!(restarted.get_status()["state"], json!("done"));

        // Same-version reinstall: the release equals the current version.
        fs::write(
            install_root.join("core").join("app").join("main.py"),
            "damaged",
        )
        .unwrap();
        let reinstall_info = restarted.check().expect("reinstall check");
        assert_eq!(reinstall_info["channels"]["beta"]["available"], json!(false));
        assert_eq!(reinstall_info["channels"]["beta"]["reinstall"], json!(true));
        assert_eq!(reinstall_info["channels"]["beta"]["reason"], json!("up_to_date"));
        let reinstall_status = restarted
            .start("beta", Some("0.9.9a".to_string()))
            .expect("reinstall start");
        assert_eq!(reinstall_status["state"], json!("checking"));
        let mut final_reinstall = restarted.get_status();
        let deadline = Instant::now() + Duration::from_secs(15);
        while Instant::now() < deadline {
            final_reinstall = restarted.get_status();
            let state = final_reinstall["state"].as_str().unwrap_or("");
            if state == "done" || state == "error" {
                break;
            }
            std::thread::sleep(Duration::from_millis(60));
        }
        assert_eq!(final_reinstall["state"], json!("done"), "{final_reinstall}");
        assert_eq!(final_reinstall["version"], json!("0.9.9a"));
        assert_eq!(
            fs::read_to_string(install_root.join("core").join("app").join("main.py")).unwrap(),
            "new core"
        );
        assert_eq!(
            fs::read_to_string(install_root.join("config.json")).unwrap(),
            "{\"user\": true}"
        );

        stop.store(true, Ordering::SeqCst);
        let _ = server.join();
        std::env::remove_var("SDRSCAN_UPDATE_API_URL");
        std::env::remove_var("SDRSCAN_UPDATE_FORCE_MODE");
        std::env::remove_var("SDRSCAN_UPDATE_SKIP_RESTART");
        let _ = fs::remove_dir_all(&base);
    }
}
