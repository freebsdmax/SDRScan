// SPDX-License-Identifier: GPL-3.0-or-later
//! Digital voice decoder child process (DSD-FME) and its RIGCTL bridge
//! (port of decoder.py).
//!
//! The tuner demodulates IQ into 48 kHz discriminator PCM
//! (`AudioChunk.digital_pcm`); this module pipes that into DSD-FME stdin and
//! turns its 8 kHz decoded voice output into the 16 kHz mono PCM the rest of
//! the server already speaks.
//!
//! DSD-FME's trunking support asks a RIGCTL server to move the VFO to a
//! granted voice channel.  A tiny RIGCTL server lives here and forwards those
//! requests to the scan engine through a callback, which shifts the software
//! VFO (or retunes the dongle) while the same decoder keeps running.
use serde_json::{json, Value};
use std::collections::{HashSet, VecDeque};
use std::ffi::{OsStr, OsString};
use std::future::Future;
use std::path::{Path, PathBuf};
use std::pin::Pin;
use std::sync::atomic::{AtomicBool, AtomicU16, Ordering};
use std::sync::{Arc, Mutex as StdMutex};
use std::time::{Duration, Instant};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::{TcpListener, TcpStream};
use tokio::process::{Child, Command};
use tokio::sync::Notify;
use tokio::task::{JoinHandle, JoinSet};

pub const INPUT_SR: usize = 48_000;
pub const OUTPUT_SR: usize = 8000;
const INPUT_QUEUE_MAX: usize = 64;

pub type BoxFutureBool = Pin<Box<dyn Future<Output = bool> + Send>>;
pub type TuneCallback = Arc<dyn Fn(i64) -> BoxFutureBool + Send + Sync>;
pub type GetFreqCallback = Arc<dyn Fn() -> i64 + Send + Sync>;

/// CLI mode flag; DSD-FME stdout format at pulse_digi_rate_out = 8000.
pub fn mode_args(mode: &str) -> Option<&'static [&'static str]> {
    match mode {
        "p25" => Some(&["-ft"]),    // P25 Phase 1 + Phase 2 (+ generic DMR trunking)
        "dmr" => Some(&["-fs"]),    // DMR BS / MS simplex and trunked systems
        "nxdn" => Some(&["-fi"]),   // NXDN48 (4800 baud)
        "nxdn96" => Some(&["-fn"]), // NXDN96 (9600 baud)
        _ => None,
    }
}

/// Output channels: p25/dmr carry slot 1 on the left and slot 2 on the right.
pub fn mode_channels(mode: &str) -> Option<usize> {
    match mode {
        "p25" | "dmr" => Some(2),
        "nxdn" | "nxdn96" => Some(1),
        _ => None,
    }
}

fn exe_name() -> &'static str {
    if cfg!(windows) {
        "dsd-fme.exe"
    } else {
        "dsd-fme"
    }
}

fn exe_names() -> Vec<&'static str> {
    if cfg!(windows) {
        vec![exe_name()]
    } else {
        // Android packages the native executable as a jniLib so it is
        // extracted into the read-only, executable nativeLibraryDir.
        vec![exe_name(), "libsdr_dsd_fme.so"]
    }
}

fn expand_user(raw: &str) -> PathBuf {
    let text = raw.trim();
    if text == "~" {
        if let Some(home) = home_dir() {
            return home;
        }
    } else if let Some(rest) = text.strip_prefix("~/").or_else(|| text.strip_prefix("~\\")) {
        if let Some(home) = home_dir() {
            return home.join(rest);
        }
    }
    PathBuf::from(text)
}

fn home_dir() -> Option<PathBuf> {
    std::env::var_os("USERPROFILE")
        .or_else(|| std::env::var_os("HOME"))
        .map(PathBuf::from)
}

fn push_unique(out: &mut Vec<PathBuf>, seen: &mut HashSet<String>, dir: PathBuf) {
    let key = dir.to_string_lossy().to_lowercase();
    if seen.insert(key) {
        out.push(dir);
    }
}

/// Candidate directories searched after the env override, mirroring
/// `decoder._candidate_dirs()`.  The env path comes first (parent directory
/// when it points at a file), then the server/exe directory layout (bundled
/// `dsd-fme/` and `vendor/windows-dsd-fme`), then repository/ancestor layouts.
pub fn candidate_dirs_for(
    env_value: Option<&str>,
    exe_dir: Option<&Path>,
    base_dir: Option<&Path>,
    cwd: Option<&Path>,
) -> Vec<PathBuf> {
    let mut dirs: Vec<PathBuf> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();
    let env = env_value.unwrap_or("").trim();
    if !env.is_empty() {
        let path = expand_user(env);
        let dir = if path.is_file() {
            path.parent().map(Path::to_path_buf).unwrap_or(path)
        } else {
            path
        };
        push_unique(&mut dirs, &mut seen, dir);
    }
    if let Some(exe_dir) = exe_dir {
        push_unique(&mut dirs, &mut seen, exe_dir.join("dsd-fme"));
        push_unique(&mut dirs, &mut seen, exe_dir.join("vendor").join("windows-dsd-fme"));
        push_unique(&mut dirs, &mut seen, exe_dir.join("vendor").join("linux-dsd-fme"));
        push_unique(&mut dirs, &mut seen, exe_dir.join("vendor").join("dsd-fme"));
        push_unique(&mut dirs, &mut seen, exe_dir.to_path_buf());
        let mut cur = exe_dir.parent();
        for _ in 0..6 {
            let Some(root) = cur else { break };
            push_unique(&mut dirs, &mut seen, root.join("vendor").join("windows-dsd-fme"));
            push_unique(&mut dirs, &mut seen, root.join("vendor").join("linux-dsd-fme"));
            push_unique(&mut dirs, &mut seen, root.join("vendor").join("dsd-fme"));
            push_unique(&mut dirs, &mut seen, root.join("dsd-fme"));
            cur = root.parent();
        }
    }
    if let Some(cwd) = cwd {
        push_unique(&mut dirs, &mut seen, cwd.join("vendor").join("windows-dsd-fme"));
        push_unique(&mut dirs, &mut seen, cwd.join("vendor").join("linux-dsd-fme"));
        push_unique(&mut dirs, &mut seen, cwd.join("vendor").join("dsd-fme"));
        push_unique(&mut dirs, &mut seen, cwd.join("dsd-fme"));
        let mut cur = cwd.parent();
        for _ in 0..4 {
            let Some(root) = cur else { break };
            push_unique(&mut dirs, &mut seen, root.join("vendor").join("windows-dsd-fme"));
            push_unique(&mut dirs, &mut seen, root.join("vendor").join("linux-dsd-fme"));
            push_unique(&mut dirs, &mut seen, root.join("vendor").join("dsd-fme"));
            push_unique(&mut dirs, &mut seen, root.join("dsd-fme"));
            cur = root.parent();
        }
    }
    if let Some(base) = base_dir {
        push_unique(&mut dirs, &mut seen, base.join("dsd-fme"));
        push_unique(&mut dirs, &mut seen, base.join("vendor").join("windows-dsd-fme"));
        push_unique(&mut dirs, &mut seen, base.join("vendor").join("dsd-fme"));
    }
    dirs
}

fn candidate_dirs() -> Vec<PathBuf> {
    let env_value = std::env::var("SDRSCAN_DSD_FME").ok();
    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(Path::to_path_buf));
    let cwd = std::env::current_dir().ok();
    let base_dir = if crate::config::is_initialized() {
        Some(crate::config::global().base_dir.clone())
    } else {
        std::env::var_os("SDRSCAN_HOME").map(PathBuf::from)
    };
    candidate_dirs_for(
        env_value.as_deref(),
        exe_dir.as_deref(),
        base_dir.as_deref(),
        cwd.as_deref(),
    )
}

fn path_names(name: &str) -> Vec<String> {
    if cfg!(windows) && Path::new(name).extension().is_none() {
        vec![format!("{name}.exe"), name.to_string()]
    } else {
        vec![name.to_string()]
    }
}

fn which_in_path(name: &str, path_var: Option<&OsStr>) -> Option<PathBuf> {
    let path_var = path_var?;
    let names = path_names(name);
    for dir in std::env::split_paths(path_var) {
        if dir.as_os_str().is_empty() {
            continue;
        }
        for n in &names {
            let candidate = dir.join(n);
            if candidate.is_file() {
                return Some(candidate);
            }
        }
    }
    None
}

/// Core of `find_dsd_fme` with injectable environment/candidates for tests.
pub fn find_dsd_fme_in(
    env_value: Option<&str>,
    candidate_dirs: &[PathBuf],
    path_var: Option<&OsStr>,
) -> Option<PathBuf> {
    let names = exe_names();
    let env = env_value.unwrap_or("").trim();
    if !env.is_empty() {
        let path = expand_user(env);
        if path.is_file() {
            return Some(path);
        }
        for name in &names {
            let candidate = path.join(name);
            if candidate.is_file() {
                return Some(candidate);
            }
        }
    }
    for directory in candidate_dirs {
        for name in &names {
            let candidate = directory.join(name);
            if candidate.is_file() {
                return Some(candidate);
            }
        }
    }
    which_in_path("dsd-fme", path_var)
}

/// Locate the DSD-FME executable (bundled, env override or PATH).
pub fn find_dsd_fme() -> Option<PathBuf> {
    let env_value = std::env::var("SDRSCAN_DSD_FME").ok();
    let dirs = candidate_dirs();
    let path_var = std::env::var_os("PATH");
    find_dsd_fme_in(env_value.as_deref(), &dirs, path_var.as_deref())
}

/// Resolve a config-relative channel map / group list path
/// (`decoder._resolve_config_path`).
pub fn resolve_config_path(value: &str, base_dir: &Path) -> Option<PathBuf> {
    let text = value.trim();
    if text.is_empty() {
        return None;
    }
    let mut path = expand_user(text);
    if !path.is_absolute() {
        path = base_dir.join(path);
    }
    if path.is_file() {
        Some(path)
    } else {
        None
    }
}

/// Build the full DSD-FME argv (including argv[0] = exe).
pub fn build_args(
    exe: &Path,
    mode: &str,
    trunking: bool,
    rigctl_port: Option<u16>,
    channel_map: Option<&Path>,
    group_list: Option<&Path>,
) -> Result<Vec<OsString>, String> {
    let flags = mode_args(mode).ok_or_else(|| format!("unsupported digital mode: {mode}"))?;
    let mut args: Vec<OsString> = Vec::with_capacity(12);
    args.push(exe.as_os_str().to_os_string());
    for flag in flags {
        args.push(OsString::from(flag));
    }
    for fixed in ["-i", "-", "-o", "-", "-s", "48000"] {
        args.push(OsString::from(fixed));
    }
    if trunking {
        let port = rigctl_port.ok_or_else(|| "RIGCTL port required for trunking".to_string())?;
        args.push(OsString::from("-T"));
        args.push(OsString::from("-U"));
        args.push(OsString::from(port.to_string()));
        if let Some(map) = channel_map {
            args.push(OsString::from("-C"));
            args.push(map.as_os_str().to_os_string());
        }
        if let Some(groups) = group_list {
            args.push(OsString::from("-G"));
            args.push(groups.as_os_str().to_os_string());
        }
    }
    Ok(args)
}

// ---------------------------------------------------------------------------
// ANSI stripping + stderr metadata parsing (port of decoder.py regexes)
// ---------------------------------------------------------------------------

fn is_word(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

/// Remove ANSI CSI sequences (`\x1b\[[0-9;]*[A-Za-z]`).
pub fn strip_ansi(s: &str) -> String {
    let chars: Vec<char> = s.chars().collect();
    let mut out = String::with_capacity(s.len());
    let mut i = 0usize;
    while i < chars.len() {
        if chars[i] == '\x1b' && i + 1 < chars.len() && chars[i + 1] == '[' {
            let mut j = i + 2;
            while j < chars.len() && (chars[j].is_ascii_digit() || chars[j] == ';') {
                j += 1;
            }
            if j < chars.len() && chars[j].is_ascii_alphabetic() {
                i = j + 1;
                continue;
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

fn matches_kw(chars: &[char], idx: usize, kw: &str, ci: bool) -> bool {
    let mut i = idx;
    for k in kw.chars() {
        if i >= chars.len() {
            return false;
        }
        let c = chars[i];
        if ci {
            if c.to_ascii_lowercase() != k.to_ascii_lowercase() {
                return false;
            }
        } else if c != k {
            return false;
        }
        i += 1;
    }
    true
}

fn skip_ws(chars: &[char], i: &mut usize) {
    while *i < chars.len() && chars[*i].is_whitespace() {
        *i += 1;
    }
}

fn is_token_char(c: char, hex: bool) -> bool {
    if hex {
        c.is_ascii_hexdigit()
    } else {
        c.is_ascii_digit()
    }
}

/// Search `\b(?:kw1|kw2|...)\s*[:=]?\s*(\d{min,max})\b` (the keyword
/// alternatives are tried in order at each word boundary, like regex).
fn search_prefixed_token(
    line: &str,
    keywords: &[&str],
    case_insensitive: bool,
    hex: bool,
    min_len: usize,
    max_len: usize,
) -> Option<String> {
    let chars: Vec<char> = line.chars().collect();
    for i in 0..chars.len() {
        if i > 0 && is_word(chars[i - 1]) {
            continue;
        }
        if !is_word(chars[i]) {
            continue;
        }
        for kw in keywords {
            if !matches_kw(&chars, i, kw, case_insensitive) {
                continue;
            }
            let mut j = i + kw.chars().count();
            skip_ws(&chars, &mut j);
            if j < chars.len() && (chars[j] == ':' || chars[j] == '=') {
                j += 1;
                skip_ws(&chars, &mut j);
            }
            let start = j;
            while j < chars.len() && is_token_char(chars[j], hex) {
                j += 1;
            }
            let count = j - start;
            if count >= min_len && count <= max_len && (j >= chars.len() || !is_word(chars[j])) {
                return Some(chars[start..j].iter().collect());
            }
        }
    }
    None
}

fn parse_sync(line: &str) -> Option<bool> {
    let chars: Vec<char> = line.chars().collect();
    for i in 0..chars.len() {
        if i > 0 && is_word(chars[i - 1]) {
            continue;
        }
        if !matches_kw(&chars, i, "Sync:", false) {
            continue;
        }
        let mut j = i + 5;
        skip_ws(&chars, &mut j);
        if j >= chars.len() || (chars[j] != '+' && chars[j] != '-') {
            continue;
        }
        let sign = chars[j];
        j += 1;
        skip_ws(&chars, &mut j);
        let start = j;
        while j < chars.len() && (chars[j].is_ascii_alphanumeric() || chars[j] == '/') {
            j += 1;
        }
        if j > start {
            return Some(sign == '+');
        }
    }
    None
}

fn parse_nac(line: &str) -> Option<String> {
    let chars: Vec<char> = line.chars().collect();
    for i in 0..chars.len() {
        if i > 0 && is_word(chars[i - 1]) {
            continue;
        }
        if !matches_kw(&chars, i, "NAC", false) {
            continue;
        }
        let after_kw = i + 3;
        let mut j = after_kw;
        skip_ws(&chars, &mut j);
        // Optional `(?:\s*/\s*CC)?`
        if j < chars.len() && chars[j] == '/' {
            let mut k = j + 1;
            skip_ws(&chars, &mut k);
            if matches_kw(&chars, k, "CC", false) {
                j = k + 2;
            } else {
                j = after_kw;
            }
        } else {
            j = after_kw;
        }
        skip_ws(&chars, &mut j);
        if j < chars.len() && (chars[j] == ':' || chars[j] == '=') {
            j += 1;
            skip_ws(&chars, &mut j);
        }
        let start = j;
        let mut k = j;
        while k < chars.len() && chars[k].is_ascii_hexdigit() {
            k += 1;
        }
        let count = k - start;
        if (2..=3).contains(&count) && (k >= chars.len() || !is_word(chars[k])) {
            let text: String = chars[start..k].iter().collect();
            return Some(text.to_ascii_uppercase());
        }
    }
    None
}

fn parse_slot(line: &str) -> Option<u64> {
    let chars: Vec<char> = line.chars().collect();
    for i in 0..chars.len() {
        if i > 0 && is_word(chars[i - 1]) {
            continue;
        }
        if !matches_kw(&chars, i, "Slot", true) {
            continue;
        }
        let mut j = i + 4;
        // `\s+`
        if j >= chars.len() || !chars[j].is_whitespace() {
            continue;
        }
        while j < chars.len() && chars[j].is_whitespace() {
            j += 1;
        }
        if j < chars.len() && chars[j].is_ascii_digit() {
            let boundary = j + 1 >= chars.len() || !is_word(chars[j + 1]);
            if boundary {
                return chars[j].to_digit(10).map(|d| d as u64);
            }
        }
    }
    None
}

#[derive(Clone, Default, Debug)]
struct MetaState {
    sync: bool,
    tg: Option<u64>,
    src: Option<u64>,
    nac: Option<String>,
    ran: Option<u64>,
    cc: Option<u64>,
    slot: Option<u64>,
}

struct OutputState {
    data: Vec<u8>,
    last_output: Option<Instant>,
}

struct Shared {
    output: StdMutex<OutputState>,
    meta: StdMutex<MetaState>,
    last_lines: StdMutex<VecDeque<String>>,
    closing: AtomicBool,
}

impl Shared {
    fn new() -> Self {
        Self {
            output: StdMutex::new(OutputState { data: Vec::new(), last_output: None }),
            meta: StdMutex::new(MetaState::default()),
            last_lines: StdMutex::new(VecDeque::new()),
            closing: AtomicBool::new(false),
        }
    }

    fn push_output(&self, data: &[u8]) {
        if data.is_empty() {
            return;
        }
        let mut out = self.output.lock().unwrap_or_else(|e| e.into_inner());
        out.data.extend_from_slice(data);
        out.last_output = Some(Instant::now());
        // Guard against unbounded growth if the child runs ahead.
        let max = INPUT_SR * 4;
        if out.data.len() > max {
            let keep = INPUT_SR * 2;
            let cut = out.data.len() - keep;
            out.data.drain(..cut);
        }
    }

    fn clear_output(&self) {
        let mut out = self.output.lock().unwrap_or_else(|e| e.into_inner());
        out.data.clear();
    }

    fn has_output_at_least(&self, needed: usize) -> bool {
        self.output.lock().unwrap_or_else(|e| e.into_inner()).data.len() >= needed
    }

    fn peek_output(&self) -> bool {
        !self.output.lock().unwrap_or_else(|e| e.into_inner()).data.is_empty()
    }

    fn record_line(&self, line: &str) {
        let mut lines = self.last_lines.lock().unwrap_or_else(|e| e.into_inner());
        lines.push_back(line.to_string());
        if lines.len() > 40 {
            for _ in 0..10 {
                lines.pop_front();
            }
        }
    }

    fn last_lines_tail(&self, n: usize) -> Vec<String> {
        let lines = self.last_lines.lock().unwrap_or_else(|e| e.into_inner());
        let skip = lines.len().saturating_sub(n);
        lines.iter().skip(skip).cloned().collect()
    }

    fn apply_parse(&self, line: &str) {
        let mut sync: Option<bool> = None;
        let mut tg = None;
        let mut src = None;
        let mut nac = None;
        let mut ran = None;
        let mut cc = None;
        let mut slot = None;
        if let Some(v) = parse_sync(line) {
            sync = Some(v);
        }
        if line.contains("Lost Sync") || line.contains("Signal Lost") {
            sync = Some(false);
        }
        if let Some(v) = search_prefixed_token(line, &["TG", "TGT", "Target"], true, false, 1, 8) {
            tg = v.parse::<u64>().ok();
        }
        if let Some(v) = search_prefixed_token(line, &["Source", "SRC"], true, false, 1, 8) {
            src = v.parse::<u64>().ok();
        }
        if let Some(v) = parse_nac(line) {
            nac = Some(v);
        }
        if let Some(v) = search_prefixed_token(line, &["RAN"], false, false, 1, 2) {
            ran = v.parse::<u64>().ok();
        }
        if let Some(v) = search_prefixed_token(line, &["Color Code"], true, false, 1, 2) {
            cc = v.parse::<u64>().ok();
        }
        if let Some(v) = parse_slot(line) {
            slot = Some(v);
        }
        let any = sync.is_some()
            || tg.is_some()
            || src.is_some()
            || nac.is_some()
            || ran.is_some()
            || cc.is_some()
            || slot.is_some();
        if !any {
            return;
        }
        let mut meta = self.meta.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(v) = sync {
            meta.sync = v;
        }
        if let Some(v) = tg {
            meta.tg = Some(v);
        }
        if let Some(v) = src {
            meta.src = Some(v);
        }
        if let Some(v) = nac {
            meta.nac = Some(v);
        }
        if let Some(v) = ran {
            meta.ran = Some(v);
        }
        if let Some(v) = cc {
            meta.cc = Some(v);
        }
        if let Some(v) = slot {
            meta.slot = Some(v);
        }
    }
}

// ---------------------------------------------------------------------------
// Raw output conversion (port of _raw_to_pcm16)
// ---------------------------------------------------------------------------

/// Convert raw DSD-FME little-endian PCM16 output (8 kHz, `channels`
/// interleaved: p25/dmr stereo, nxdn mono) into 16 kHz mono PCM16LE.
pub fn raw_to_pcm16(raw: &[u8], channels: usize) -> Vec<u8> {
    if raw.is_empty() {
        return Vec::new();
    }
    let samples: Vec<i16> = raw
        .chunks_exact(2)
        .map(|b| i16::from_le_bytes([b[0], b[1]]))
        .collect();
    if samples.is_empty() {
        return Vec::new();
    }
    let mono: Vec<i16> = if channels == 2 {
        // P25 duplicates mono voice on both channels; DMR puts slot 1 on
        // the left and slot 2 on the right.  Averaging is safe in both
        // cases (summing duplicated P25 voice would clip at full scale).
        samples
            .chunks_exact(2)
            .map(|p| ((p[0] as i32 + p[1] as i32) >> 1) as i16)
            .collect()
    } else {
        samples
    };
    let n = mono.len();
    if n == 0 {
        return Vec::new();
    }
    // 8 kHz -> 16 kHz: interleave the sample and the midpoint to the next one.
    let mut up = vec![0i16; n * 2];
    for (i, &s) in mono.iter().enumerate() {
        up[2 * i] = s;
    }
    if n > 1 {
        for k in 0..n - 1 {
            up[2 * k + 1] = ((mono[k] as i32 + mono[k + 1] as i32) >> 1) as i16;
        }
    }
    up[2 * (n - 1) + 1] = mono[n - 1];
    let mut bytes = Vec::with_capacity(up.len() * 2);
    for s in up {
        bytes.extend_from_slice(&s.to_le_bytes());
    }
    bytes
}

// ---------------------------------------------------------------------------
// Input queue feeding the child's stdin
// ---------------------------------------------------------------------------

struct InputQueue {
    q: StdMutex<VecDeque<Vec<u8>>>,
    notify: Notify,
    closed: AtomicBool,
}

impl InputQueue {
    fn new() -> Self {
        Self {
            q: StdMutex::new(VecDeque::with_capacity(INPUT_QUEUE_MAX)),
            notify: Notify::new(),
            closed: AtomicBool::new(false),
        }
    }

    fn reset(&self) {
        self.q.lock().unwrap_or_else(|e| e.into_inner()).clear();
        self.closed.store(false, Ordering::Release);
    }

    fn push(&self, item: Vec<u8>) {
        {
            let mut q = self.q.lock().unwrap_or_else(|e| e.into_inner());
            while q.len() >= INPUT_QUEUE_MAX {
                q.pop_front();
            }
            q.push_back(item);
        }
        self.notify.notify_one();
    }

    fn close(&self) {
        self.closed.store(true, Ordering::Release);
        self.q.lock().unwrap_or_else(|e| e.into_inner()).clear();
        self.notify.notify_waiters();
    }

    async fn pop(&self) -> Option<Vec<u8>> {
        loop {
            let notified = self.notify.notified();
            tokio::pin!(notified);
            notified.as_mut().enable();
            {
                let mut q = self.q.lock().unwrap_or_else(|e| e.into_inner());
                if let Some(v) = q.pop_front() {
                    return Some(v);
                }
                if self.closed.load(Ordering::Acquire) {
                    return None;
                }
            }
            notified.await;
        }
    }
}

async fn writer_loop(mut stdin: tokio::process::ChildStdin, input: Arc<InputQueue>) {
    while let Some(item) = input.pop().await {
        if stdin.write_all(&item).await.is_err() {
            break;
        }
        if stdin.flush().await.is_err() {
            break;
        }
    }
    let _ = stdin.shutdown().await;
}

async fn stdout_loop(mut stdout: tokio::process::ChildStdout, shared: Arc<Shared>) {
    let mut buf = [0u8; 4096];
    loop {
        match stdout.read(&mut buf).await {
            Ok(0) => break,
            Ok(n) => shared.push_output(&buf[..n]),
            Err(_) => break,
        }
    }
}

fn truncate_chars(s: &str, max_chars: usize) -> String {
    s.chars().take(max_chars).collect()
}

async fn stderr_loop(mut stderr: tokio::process::ChildStderr, shared: Arc<Shared>, mode: String) {
    let mut reader = BufReader::new(&mut stderr);
    let mut raw: Vec<u8> = Vec::new();
    loop {
        raw.clear();
        match reader.read_until(b'\n', &mut raw).await {
            Ok(0) => break,
            Ok(_) => {}
            Err(_) => break,
        }
        let decoded = String::from_utf8_lossy(&raw);
        let line = strip_ansi(&decoded).trim().to_string();
        if line.is_empty() {
            continue;
        }
        shared.record_line(&line);
        shared.apply_parse(&line);
        let low = line.to_lowercase();
        if ["error", "failure", "couldn't", "not found", "exiting"]
            .iter()
            .any(|word| low.contains(word))
        {
            eprintln!("[dsd-fme][{}]: {}", mode, truncate_chars(&line, 200));
        }
    }
    shared.meta.lock().unwrap_or_else(|e| e.into_inner()).sync = false;
}

// ---------------------------------------------------------------------------
// RIGCTL bridge
// ---------------------------------------------------------------------------

struct RigctlCtx {
    on_tune: TuneCallback,
    get_freq: GetFreqCallback,
}

impl RigctlCtx {
    async fn handle(&self, cmd: &str) -> String {
        if cmd.is_empty() {
            return "RPRT 0\n".to_string();
        }
        let head = cmd.chars().next().unwrap_or('\0');
        if head == 'f' && cmd.trim() == "f" {
            let freq = (self.get_freq)();
            return format!("{freq}\n");
        }
        if head == 'F' || head == 'f' {
            let parts: Vec<&str> = cmd.split_whitespace().collect();
            if parts.len() >= 2 {
                let parsed = parts[1]
                    .parse::<f64>()
                    .ok()
                    .filter(|v| v.is_finite())
                    .map(|v| v.round_ties_even());
                let Some(freq) = parsed else {
                    return "RPRT 1\n".to_string();
                };
                let ok = (self.on_tune)(freq as i64).await;
                return if ok { "RPRT 0\n".to_string() } else { "RPRT 1\n".to_string() };
            }
            return "RPRT 1\n".to_string();
        }
        if head == 'l' {
            if cmd.to_uppercase().contains("SQL") {
                return "-70.0\n".to_string();
            }
            return "-70.0\n".to_string();
        }
        // "M NFM <bw>" and other RIGCTL setters are accepted as no-ops.
        "RPRT 0\n".to_string()
    }
}

async fn rigctl_connection(stream: TcpStream, ctx: Arc<RigctlCtx>) {
    let (read_half, mut write_half) = stream.into_split();
    let mut reader = BufReader::new(read_half);
    let mut raw: Vec<u8> = Vec::new();
    loop {
        raw.clear();
        match reader.read_until(b'\n', &mut raw).await {
            Ok(0) => break,
            Ok(_) => {}
            Err(_) => break,
        }
        let decoded = String::from_utf8_lossy(&raw);
        let cmd = decoded.trim().to_string();
        let reply = ctx.handle(&cmd).await;
        if tokio::time::timeout(Duration::from_secs(1), write_half.write_all(reply.as_bytes()))
            .await
            .map(|r| r.is_err())
            .unwrap_or(true)
        {
            break;
        }
        if tokio::time::timeout(Duration::from_secs(1), write_half.flush())
            .await
            .map(|r| r.is_err())
            .unwrap_or(true)
        {
            break;
        }
    }
    let _ = write_half.shutdown().await;
}

async fn rigctl_accept_loop(listener: TcpListener, ctx: Arc<RigctlCtx>) {
    let mut conns: JoinSet<()> = JoinSet::new();
    loop {
        tokio::select! {
            accepted = listener.accept() => {
                match accepted {
                    Ok((stream, _addr)) => {
                        let ctx = ctx.clone();
                        conns.spawn(async move { rigctl_connection(stream, ctx).await });
                    }
                    Err(_) => break,
                }
            }
            Some(_) = conns.join_next(), if !conns.is_empty() => {}
        }
    }
}

// ---------------------------------------------------------------------------
// DsdFmeDecoder
// ---------------------------------------------------------------------------

/// One running DSD-FME process for one digital mode.
pub struct DsdFmeDecoder {
    mode: String,
    channels: usize,
    trunking: bool,
    ctx: Arc<RigctlCtx>,
    shared: Arc<Shared>,
    input: Arc<InputQueue>,
    proc: StdMutex<Option<Child>>,
    tasks: StdMutex<Vec<JoinHandle<()>>>,
    exe: StdMutex<Option<PathBuf>>,
    rigctl_port: AtomicU16,
}

fn dsd_trunking_config() -> bool {
    if crate::config::is_initialized() {
        crate::config::global().dsd_trunking
    } else {
        true
    }
}

impl DsdFmeDecoder {
    pub fn new(
        mode: &str,
        trunking: bool,
        on_tune: TuneCallback,
        get_freq: GetFreqCallback,
    ) -> Result<Self, String> {
        let channels = mode_channels(mode).ok_or_else(|| format!("unsupported digital mode: {mode}"))?;
        Ok(Self {
            mode: mode.to_string(),
            channels,
            trunking: bool::from(trunking && dsd_trunking_config()),
            ctx: Arc::new(RigctlCtx { on_tune, get_freq }),
            shared: Arc::new(Shared::new()),
            input: Arc::new(InputQueue::new()),
            proc: StdMutex::new(None),
            tasks: StdMutex::new(Vec::new()),
            exe: StdMutex::new(None),
            rigctl_port: AtomicU16::new(0),
        })
    }

    pub fn mode(&self) -> &str {
        &self.mode
    }

    pub fn channels(&self) -> usize {
        self.channels
    }

    pub fn trunking(&self) -> bool {
        self.trunking
    }

    pub fn exe(&self) -> Option<PathBuf> {
        self.exe.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    pub fn rigctl_port(&self) -> Option<u16> {
        let port = self.rigctl_port.load(Ordering::Acquire);
        if port == 0 { None } else { Some(port) }
    }

    pub fn alive(&self) -> bool {
        if self.shared.closing.load(Ordering::Acquire) {
            return false;
        }
        let mut guard = self.proc.lock().unwrap_or_else(|e| e.into_inner());
        match guard.as_mut() {
            Some(child) => matches!(child.try_wait(), Ok(None)),
            None => false,
        }
    }

    // -- lifecycle ------------------------------------------------------
    pub async fn start(&self) -> Result<(), String> {
        let exe = find_dsd_fme().ok_or_else(|| "DSD-FME executable not found".to_string())?;
        // Resolve relative overrides before changing the child's working
        // directory to the executable's folder.
        let exe = std::path::absolute(&exe).unwrap_or(exe);
        let (channel_map, group_list) = if self.trunking && crate::config::is_initialized() {
            let cfg = crate::config::global();
            (
                resolve_config_path(&cfg.dsd_channel_map, &cfg.base_dir),
                resolve_config_path(&cfg.dsd_group_list, &cfg.base_dir),
            )
        } else {
            (None, None)
        };
        let listener = if self.trunking {
            let listener = TcpListener::bind(("127.0.0.1", 0))
                .await
                .map_err(|e| format!("RIGCTL bind failed: {e}"))?;
            let port = listener
                .local_addr()
                .map_err(|e| format!("RIGCTL local_addr failed: {e}"))?
                .port();
            self.rigctl_port.store(port, Ordering::Release);
            Some(listener)
        } else {
            self.rigctl_port.store(0, Ordering::Release);
            None
        };
        let port = if self.trunking { self.rigctl_port() } else { None };
        let args = match build_args(
            &exe,
            &self.mode,
            self.trunking,
            port,
            channel_map.as_deref(),
            group_list.as_deref(),
        ) {
            Ok(a) => a,
            Err(e) => {
                self.rigctl_port.store(0, Ordering::Release);
                return Err(e);
            }
        };

        let mut cmd = Command::new(&args[0]);
        cmd.args(&args[1..]);
        cmd.stdin(std::process::Stdio::piped());
        cmd.stdout(std::process::Stdio::piped());
        cmd.stderr(std::process::Stdio::piped());
        if let Some(dir) = exe.parent() {
            let cwd = dir.canonicalize().unwrap_or_else(|_| dir.to_path_buf());
            cmd.current_dir(cwd);
        }
        // Cygwin prints a bash warning otherwise when starting without a tty.
        if std::env::var_os("CYGWIN").is_none() {
            cmd.env("CYGWIN", "nodosfilewarning");
        }
        cmd.kill_on_drop(true);
        #[cfg(windows)]
        {
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        let mut child = match cmd.spawn() {
            Ok(c) => c,
            Err(e) => {
                self.rigctl_port.store(0, Ordering::Release);
                return Err(format!("failed to start DSD-FME: {e}"));
            }
        };
        let (Some(stdin), Some(stdout), Some(stderr)) =
            (child.stdin.take(), child.stdout.take(), child.stderr.take())
        else {
            let _ = child.start_kill();
            self.rigctl_port.store(0, Ordering::Release);
            return Err("DSD-FME pipes unavailable".to_string());
        };
        self.exe.lock().unwrap_or_else(|e| e.into_inner()).replace(exe.clone());
        self.input.reset();
        self.shared.closing.store(false, Ordering::Release);
        self.shared.clear_output();
        {
            let mut meta = self.shared.meta.lock().unwrap_or_else(|e| e.into_inner());
            *meta = MetaState::default();
        }
        *self.proc.lock().unwrap_or_else(|e| e.into_inner()) = Some(child);

        let mut handles: Vec<JoinHandle<()>> = Vec::new();
        handles.push(tokio::spawn(writer_loop(stdin, self.input.clone())));
        handles.push(tokio::spawn(stdout_loop(stdout, self.shared.clone())));
        handles.push(tokio::spawn(stderr_loop(
            stderr,
            self.shared.clone(),
            self.mode.clone(),
        )));
        if let Some(listener) = listener {
            handles.push(tokio::spawn(rigctl_accept_loop(listener, self.ctx.clone())));
        }
        self.tasks.lock().unwrap_or_else(|e| e.into_inner()).extend(handles);

        tokio::time::sleep(Duration::from_millis(30)).await;
        let exited: Option<String> = {
            let mut guard = self.proc.lock().unwrap_or_else(|e| e.into_inner());
            match guard.as_mut() {
                Some(child) => match child.try_wait() {
                    Ok(Some(status)) => Some(status.to_string()),
                    Ok(None) => None,
                    Err(e) => Some(e.to_string()),
                },
                None => Some("stopped".to_string()),
            }
        };
        if let Some(code) = exited {
            let tail = self.shared.last_lines_tail(3).join(" | ");
            let msg = format!("DSD-FME exited immediately ({code}): {tail}");
            self.stop().await;
            return Err(msg);
        }
        eprintln!(
            "[dsd-fme] started: mode={} trunking={} exe={}",
            self.mode,
            self.trunking,
            exe.display()
        );
        Ok(())
    }

    pub async fn stop(&self) {
        self.shared.closing.store(true, Ordering::Release);
        self.input.close();
        let tasks: Vec<JoinHandle<()>> =
            std::mem::take(&mut *self.tasks.lock().unwrap_or_else(|e| e.into_inner()));
        for handle in &tasks {
            handle.abort();
        }
        for handle in tasks {
            let _ = handle.await;
        }
        let child = self.proc.lock().unwrap_or_else(|e| e.into_inner()).take();
        if let Some(mut child) = child {
            if matches!(child.try_wait(), Ok(None)) {
                let _ = child.start_kill();
            }
            if tokio::time::timeout(Duration::from_millis(1500), child.wait())
                .await
                .is_err()
            {
                let _ = child.start_kill();
                let _ = tokio::time::timeout(Duration::from_millis(1000), child.wait()).await;
            }
        }
        self.rigctl_port.store(0, Ordering::Release);
        self.shared.clear_output();
    }

    // -- audio in/out ---------------------------------------------------
    pub fn feed(&self, pcm48: &[u8]) {
        if pcm48.is_empty() || !self.alive() {
            return;
        }
        self.input.push(pcm48.to_vec());
    }

    /// Return `target_bytes` of 16 kHz mono PCM (zeros when silent).
    pub async fn read_pcm16(&self, target_bytes: usize) -> Vec<u8> {
        if target_bytes == 0 {
            return Vec::new();
        }
        let channels = self.channels;
        let frame_bytes = channels * 2;
        let raw_target = if channels == 2 { target_bytes } else { target_bytes / 2 };
        if !self.alive() && !self.shared.peek_output() {
            return vec![0u8; target_bytes];
        }

        // If voice is actively flowing, give the child a couple of ms to fill
        // the current block; never wait while it is silent.
        if !self.shared.has_output_at_least(raw_target) {
            let (buffered, recent) = {
                let out = self.shared.output.lock().unwrap_or_else(|e| e.into_inner());
                (
                    out.data.len(),
                    out.last_output
                        .map(|t| t.elapsed() < Duration::from_millis(300))
                        .unwrap_or(false),
                )
            };
            if buffered > 0 && recent {
                tokio::time::sleep(Duration::from_millis(4)).await;
            }
        }

        let raw: Vec<u8> = {
            let mut out = self.shared.output.lock().unwrap_or_else(|e| e.into_inner());
            let available = out.data.len() - (out.data.len() % frame_bytes);
            let mut take = available.min(raw_target);
            take -= take % frame_bytes;
            if take > 0 {
                out.data.drain(..take).collect()
            } else {
                Vec::new()
            }
        };
        let mut out16 = raw_to_pcm16(&raw, channels);
        if out16.len() < target_bytes {
            out16.resize(target_bytes, 0);
        } else if out16.len() > target_bytes {
            out16.truncate(target_bytes);
        }
        out16
    }

    /// Offline playback: wait up to `timeout` for enough decoded output to
    /// cover `target_bytes`, then return exactly `target_bytes` (zero-padded
    /// when the channel carried no voice). Unlike `read_pcm16` this tolerates
    /// silent/sync-less spans without stalling the live scan loop.
    pub async fn read_pcm16_wait(&self, target_bytes: usize, timeout: Duration) -> Vec<u8> {
        if target_bytes == 0 {
            return Vec::new();
        }
        let raw_target = if self.channels == 2 { target_bytes } else { target_bytes / 2 };
        let deadline = Instant::now() + timeout;
        loop {
            if self.shared.has_output_at_least(raw_target) || !self.alive() {
                break;
            }
            if Instant::now() >= deadline {
                break;
            }
            tokio::time::sleep(Duration::from_millis(3)).await;
        }
        self.read_pcm16(target_bytes).await
    }

    /// Drop any decoded audio buffered so far (used after an offline seek).
    pub fn clear_output(&self) {
        self.shared.clear_output();
    }

    // -- RIGCTL commands ------------------------------------------------
    pub async fn handle_rigctl(&self, cmd: &str) -> String {
        self.ctx.handle(cmd).await
    }

    pub fn info(&self) -> Value {
        let meta = self.shared.meta.lock().unwrap_or_else(|e| e.into_inner()).clone();
        json!({
            "available": true,
            "running": self.alive(),
            "mode": self.mode,
            "trunking": self.trunking,
            "sync": meta.sync,
            "tg": meta.tg,
            "src": meta.src,
            "nac": meta.nac,
            "ran": meta.ran,
            "cc": meta.cc,
            "slot": meta.slot,
        })
    }

    /// Last decoder message, for diagnostics/tests.
    pub fn status_line(&self) -> String {
        self.shared
            .last_lines
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .back()
            .cloned()
            .unwrap_or_default()
    }
}

impl Drop for DsdFmeDecoder {
    fn drop(&mut self) {
        self.shared.closing.store(true, Ordering::Release);
        self.input.close();
        if let Ok(mut guard) = self.proc.lock() {
            if let Some(mut child) = guard.take() {
                let _ = child.start_kill();
            }
        }
        if let Ok(mut tasks) = self.tasks.lock() {
            for handle in tasks.drain(..) {
                handle.abort();
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicI64;

    fn cb(
        tune: impl Fn(i64) -> bool + Send + Sync + 'static,
        freq: i64,
    ) -> (TuneCallback, GetFreqCallback) {
        let tune = Arc::new(tune);
        (
            Arc::new(move |f| {
                let r = tune(f);
                Box::pin(async move { r })
            }),
            Arc::new(move || freq),
        )
    }

    fn make_decoder(mode: &str, trunking: bool) -> DsdFmeDecoder {
        let (on_tune, get_freq) = cb(|_| true, 145_500_000);
        DsdFmeDecoder::new(mode, trunking, on_tune, get_freq).expect("decoder")
    }

    fn temp_dir(tag: &str) -> PathBuf {
        static COUNTER: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
        let n = COUNTER.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "sdrscan-rust-decoder-{tag}-{}-{n}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn touch(path: &Path) {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).unwrap();
        }
        std::fs::write(path, b"x").unwrap();
    }

    #[test]
    fn mode_args_and_channels_match_python() {
        assert_eq!(mode_args("p25"), Some(&["-ft"][..]));
        assert_eq!(mode_args("dmr"), Some(&["-fs"][..]));
        assert_eq!(mode_args("nxdn"), Some(&["-fi"][..]));
        assert_eq!(mode_args("nxdn96"), Some(&["-fn"][..]));
        assert_eq!(mode_args("nfm"), None);
        assert_eq!(mode_channels("p25"), Some(2));
        assert_eq!(mode_channels("dmr"), Some(2));
        assert_eq!(mode_channels("nxdn"), Some(1));
        assert_eq!(mode_channels("nxdn96"), Some(1));
        assert_eq!(mode_channels("wfm"), None);
        assert!(DsdFmeDecoder::new("analog", false, cb(|_| true, 0).0, cb(|_| true, 0).1).is_err());
        assert!(make_decoder("p25", false).mode() == "p25");
        assert_eq!(make_decoder("dmr", false).channels(), 2);
        assert_eq!(make_decoder("nxdn96", false).channels(), 1);
    }

    #[test]
    fn build_args_matches_python() {
        let exe = Path::new(r"D:\sdrscan-rust\vendor\windows-dsd-fme\dsd-fme.exe");
        let base = build_args(exe, "p25", false, None, None, None).unwrap();
        let base_s: Vec<String> = base.iter().map(|a| a.to_string_lossy().into_owned()).collect();
        assert_eq!(
            base_s,
            vec![
                exe.to_string_lossy().into_owned(),
                "-ft".into(),
                "-i".into(),
                "-".into(),
                "-o".into(),
                "-".into(),
                "-s".into(),
                "48000".into()
            ]
        );
        for (mode, flag) in [("dmr", "-fs"), ("nxdn", "-fi"), ("nxdn96", "-fn")] {
            let args = build_args(exe, mode, false, None, None, None).unwrap();
            assert_eq!(args[1], OsString::from(flag));
        }
        let map = Path::new("C:/data/channel_map.csv");
        let groups = Path::new("C:/data/group.csv");
        let trunk = build_args(exe, "dmr", true, Some(4532), Some(map), Some(groups)).unwrap();
        let trunk_s: Vec<String> = trunk.iter().map(|a| a.to_string_lossy().into_owned()).collect();
        assert_eq!(
            trunk_s[8..],
            vec![
                "-T".to_string(),
                "-U".into(),
                "4532".into(),
                "-C".into(),
                "C:/data/channel_map.csv".into(),
                "-G".into(),
                "C:/data/group.csv".into()
            ]
        );
        let t2 = build_args(exe, "p25", true, Some(1234), None, None).unwrap();
        let t2_s: Vec<String> = t2.iter().map(|a| a.to_string_lossy().into_owned()).collect();
        assert_eq!(t2_s[8..], vec!["-T", "-U", "1234"]);
        assert!(build_args(exe, "dmr", true, None, None, None).is_err());
        assert!(build_args(exe, "nfm", false, None, None, None).is_err());
    }

    #[test]
    fn resolve_config_path_behaviour() {
        let dir = temp_dir("cfgpath");
        let base = dir.join("base");
        std::fs::create_dir_all(&base).unwrap();
        touch(&base.join("channel_map.csv"));
        let abs = dir.join("abs_group.csv");
        touch(&abs);
        assert_eq!(
            resolve_config_path("channel_map.csv", &base),
            Some(base.join("channel_map.csv"))
        );
        assert_eq!(resolve_config_path(&abs.to_string_lossy(), &base), Some(abs.clone()));
        assert_eq!(resolve_config_path("missing.csv", &base), None);
        assert_eq!(resolve_config_path("   ", &base), None);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn find_search_order_env_candidates_path() {
        let root = temp_dir("find");
        let env_file = root.join("my-custom-decoder.exe");
        touch(&env_file);
        // Env pointing directly at a file wins over everything else.
        let pick = find_dsd_fme_in(
            Some(&env_file.to_string_lossy()),
            &[root.join("cands")],
            None,
        );
        assert_eq!(pick, Some(env_file.clone()));

        // Env pointing at a directory is searched before candidate dirs.
        let env_dir = root.join("envdir");
        touch(&env_dir.join(exe_name()));
        let cand_dir = root.join("canddir");
        touch(&cand_dir.join(exe_name()));
        let pick = find_dsd_fme_in(
            Some(&env_dir.to_string_lossy()),
            &[cand_dir.clone()],
            None,
        );
        assert_eq!(pick, Some(env_dir.join(exe_name())));

        // Candidate directories are searched in order after env.
        let empty = root.join("empty");
        std::fs::create_dir_all(&empty).unwrap();
        let cand2 = root.join("cand2");
        touch(&cand2.join(exe_name()));
        let pick = find_dsd_fme_in(
            Some("  "),
            &[empty.clone(), cand2.clone()],
            None,
        );
        assert_eq!(pick, Some(cand2.join(exe_name())));

        // PATH fallback.
        let path_dir = root.join("pathbin");
        touch(&path_dir.join(if cfg!(windows) { "dsd-fme.exe" } else { "dsd-fme" }));
        let path_var = std::env::join_paths([root.join("no-such-bin"), path_dir.clone()]).unwrap();
        let pick = find_dsd_fme_in(None, &[empty.clone()], Some(&path_var));
        assert_eq!(pick, Some(path_dir.join(exe_name())));
        // Nothing found.
        let empty_path = std::env::join_paths([root.join("no-such-bin")]).unwrap();
        assert_eq!(find_dsd_fme_in(None, &[empty.clone()], Some(&empty_path)), None);
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn candidate_dirs_order_follows_python_layout() {
        let base = temp_dir("cands");
        let root = base.join("repo");
        let exe_dir = root.join("server").join("dist");
        let env_file = root.join("env").join("dsd-fme.exe");
        touch(&env_file);
        let dirs = candidate_dirs_for(
            Some(&env_file.to_string_lossy()),
            Some(&exe_dir),
            None,
            None,
        );
        // 1. env parent dir
        assert_eq!(dirs[0], root.join("env"));
        // 2. bundled dsd-fme next to the exe
        assert_eq!(dirs[1], exe_dir.join("dsd-fme"));
        assert_eq!(dirs[2], exe_dir.join("vendor").join("windows-dsd-fme"));
        assert!(dirs.contains(&exe_dir));
        // 3. repository ancestors
        assert!(dirs.contains(&root.join("vendor").join("windows-dsd-fme")));
        assert!(dirs.contains(&root.join("dsd-fme")));
        // env dir appears only once
        assert_eq!(dirs.iter().filter(|d| **d == root.join("env")).count(), 1);
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn strip_and_parse_lines_like_python() {
        assert_eq!(strip_ansi("\x1b[32mSync: +P25\x1b[0m"), "Sync: +P25");
        assert_eq!(strip_ansi("a\x1b[1;31mb\x1b[0mc"), "abc");
        assert_eq!(strip_ansi("plain"), "plain");

        let d = make_decoder("p25", false);
        d.shared.apply_parse("Sync: +DMR  | Color Code=07 | VC1 ");
        let m = d.shared.meta.lock().unwrap().clone();
        assert!(m.sync);
        assert_eq!(m.cc, Some(7));
        assert_eq!(m.slot, None);
        assert_eq!(m.tg, None);

        d.shared.apply_parse("Sync: -DMR MS/DM MODE/MONO");
        assert!(!d.shared.meta.lock().unwrap().sync);

        d.shared.apply_parse("Signal Lost");
        assert!(!d.shared.meta.lock().unwrap().sync);

        d.shared.apply_parse("T: 00001234; SRC: 00004321; NAC: 293;");
        {
            let m = d.shared.meta.lock().unwrap();
            assert_eq!(m.src, Some(4321));
            assert_eq!(m.tg, None);
            assert_eq!(m.nac.as_deref(), Some("293"));
        }
        d.shared.apply_parse("NAC/CC: 2a;");
        assert_eq!(d.shared.meta.lock().unwrap().nac.as_deref(), Some("2A"));
        d.shared.apply_parse("NAC: 2A3B");
        assert_eq!(d.shared.meta.lock().unwrap().nac.as_deref(), Some("2A"), "4 hex digits do not match");

        d.shared.apply_parse("Active Group Ch: 12 TG: 345; ");
        assert_eq!(d.shared.meta.lock().unwrap().tg, Some(345));
        d.shared.apply_parse("- Source: 1234 Target: 5678 ");
        {
            let m = d.shared.meta.lock().unwrap();
            assert_eq!(m.src, Some(1234));
            assert_eq!(m.tg, Some(5678));
        }
        d.shared.apply_parse("Target: 123456789");
        assert_eq!(d.shared.meta.lock().unwrap().tg, Some(5678), "9 digits rejected");
        d.shared.apply_parse("Slot 2 - SRC: 11; TGT: 22;");
        {
            let m = d.shared.meta.lock().unwrap();
            assert_eq!(m.slot, Some(2));
            assert_eq!(m.src, Some(11));
            assert_eq!(m.tg, Some(22));
        }
        d.shared.apply_parse("RAN: 12");
        assert_eq!(d.shared.meta.lock().unwrap().ran, Some(12));
        d.shared.apply_parse("RAN: 123");
        assert_eq!(d.shared.meta.lock().unwrap().ran, Some(12), "3 digits rejected");

        d.shared.apply_parse("Sync: +NXDN");
        assert!(d.shared.meta.lock().unwrap().sync);
        d.shared.apply_parse("Sync: no sync");
        // no +/- sign: untouched
        assert!(d.shared.meta.lock().unwrap().sync);

        let info = d.info();
        assert_eq!(info["available"], true);
        assert_eq!(info["running"], false);
        assert_eq!(info["mode"], "p25");
        assert_eq!(info["trunking"], false);
        assert_eq!(info["sync"], true);
        assert_eq!(info["tg"], 22);
        assert_eq!(info["src"], 11);
        assert_eq!(info["nac"], "2A");
        assert_eq!(info["ran"], 12);
        assert_eq!(info["cc"], 7);
        assert_eq!(info["slot"], 2);
    }

    #[test]
    fn raw_to_pcm16_upsamples_and_averages() {
        // mono: [100, -100] -> up [100, 0, -100, -100]
        let raw: Vec<u8> = [100i16, -100i16].iter().flat_map(|s| s.to_le_bytes()).collect();
        let out = raw_to_pcm16(&raw, 1);
        let vals: Vec<i16> = out.chunks_exact(2).map(|c| i16::from_le_bytes([c[0], c[1]])).collect();
        assert_eq!(vals, vec![100, 0, -100, -100]);

        // single sample: [250] -> [250, 250]
        let raw = 250i16.to_le_bytes();
        let vals: Vec<i16> = raw_to_pcm16(&raw, 1)
            .chunks_exact(2)
            .map(|c| i16::from_le_bytes([c[0], c[1]]))
            .collect();
        assert_eq!(vals, vec![250, 250]);

        // stereo: (1,0)->0, (3,-4)->floor(-0.5) = -1, then upsample
        // mono [0, -1] -> [0, floor(-0.5)=-1, -1, -1]
        let pairs = [(1i16, 0i16), (3, -4)];
        let raw: Vec<u8> = pairs.iter().flat_map(|(l, r)| [l.to_le_bytes(), r.to_le_bytes()]).flatten().collect();
        let out = raw_to_pcm16(&raw, 2);
        let vals: Vec<i16> = out.chunks_exact(2).map(|c| i16::from_le_bytes([c[0], c[1]])).collect();
        assert_eq!(vals, vec![0, -1, -1, -1]);

        assert!(raw_to_pcm16(&[], 2).is_empty());
    }

    #[tokio::test]
    async fn read_pcm16_buffering_lengths_and_alignment() {
        // Silent/not running: zeros of exact target length.
        let d = make_decoder("dmr", false);
        assert_eq!(d.read_pcm16(0).await.len(), 0);
        assert_eq!(d.read_pcm16(10).await, vec![0u8; 10]);

        // Stereo (DMR): one raw frame is 4 bytes (left=100, right=100).
        // 5 raw bytes contain one aligned frame (4) + 1 leftover byte.
        let frame: Vec<u8> = [100i16, 100i16]
            .iter()
            .flat_map(|v| v.to_le_bytes())
            .collect();
        assert_eq!(frame, vec![100, 0, 100, 0]);
        let mut data = frame.clone();
        data.push(0x7f);
        d.shared.push_output(&data);
        let out = d.read_pcm16(4).await;
        assert_eq!(out.len(), 4);
        // (100+100)>>1=100 -> up [100,100] -> bytes 100,100
        let vals: Vec<i16> = out.chunks_exact(2).map(|c| i16::from_le_bytes([c[0], c[1]])).collect();
        assert_eq!(vals, vec![100, 100]);
        // leftover 1 byte remains, no full frame yet
        assert_eq!(d.shared.output.lock().unwrap().data.len(), 1);

        // Push 3 more bytes to complete the next frame; alignment survives.
        d.shared.push_output(&[100, 0, 100]);
        // target 4 => raw_target 4; only 4 aligned bytes available => 4 bytes out + padded to target 6? use 6
        let out = d.read_pcm16(6).await;
        assert_eq!(out.len(), 6);
        assert_eq!(&out[4..], &[0, 0]);
        assert!(d.shared.output.lock().unwrap().data.is_empty());

        // Padding when insufficient raw data; target 12, 1 frame (4 raw) -> 4 decoded + 8 zeros.
        d.shared.push_output(&frame);
        let out = d.read_pcm16(12).await;
        assert_eq!(out.len(), 12);
        assert_eq!(&out[..4], &[100u8, 0, 100, 0]);
        assert_eq!(&out[4..], &[0u8; 8]);

        // Mono (NXDN): raw_target = target/2. 2 raw frames = 2 samples -> upsample 4 samples = 8 bytes.
        let m = make_decoder("nxdn", false);
        let raw: Vec<u8> = [10i16, 20i16].iter().flat_map(|s| s.to_le_bytes()).collect();
        m.shared.push_output(&raw);
        let out = m.read_pcm16(8).await;
        let vals: Vec<i16> = out.chunks_exact(2).map(|c| i16::from_le_bytes([c[0], c[1]])).collect();
        assert_eq!(vals, vec![10, 15, 20, 20]);

        // Buffer is capped to 2 * INPUT_SR bytes, keeping the newest data.
        let cap = make_decoder("dmr", false);
        let big: Vec<u8> = (0..(INPUT_SR * 4 + 123)).map(|i| (i % 251) as u8).collect();
        cap.shared.push_output(&big);
        let held = cap.shared.output.lock().unwrap().data.len();
        assert_eq!(held, INPUT_SR * 2);
        assert_eq!(
            &cap.shared.output.lock().unwrap().data[..],
            &big[big.len() - INPUT_SR * 2..]
        );
    }

    #[tokio::test]
    async fn rigctl_commands_match_python() {
        let tuned = Arc::new(AtomicI64::new(0));
        let tuned_cb = tuned.clone();
        let on_tune: TuneCallback = Arc::new(move |f| {
            let t = tuned_cb.clone();
            Box::pin(async move {
                t.store(f, Ordering::SeqCst);
                true
            })
        });
        let get_freq: GetFreqCallback = Arc::new(|| 145_500_000);
        let d = DsdFmeDecoder::new("p25", false, on_tune, get_freq).unwrap();
        assert_eq!(d.handle_rigctl("").await, "RPRT 0\n");
        assert_eq!(d.handle_rigctl("f").await, "145500000\n");
        assert_eq!(d.handle_rigctl("f 123").await, "RPRT 0\n");
        assert_eq!(tuned.load(Ordering::SeqCst), 123, "lower-case f <n> tunes too");
        assert_eq!(d.handle_rigctl("F 851012500").await, "RPRT 0\n");
        assert_eq!(tuned.load(Ordering::SeqCst), 851_012_500);
        // Python's round() is banker's rounding (ties to even).
        assert_eq!(d.handle_rigctl("F 100000001.5").await, "RPRT 0\n");
        assert_eq!(tuned.load(Ordering::SeqCst), 100_000_002);
        assert_eq!(d.handle_rigctl("F 100000000.5").await, "RPRT 0\n");
        assert_eq!(tuned.load(Ordering::SeqCst), 100_000_000);
        assert_eq!(d.handle_rigctl("F").await, "RPRT 1\n");
        assert_eq!(d.handle_rigctl("F nope").await, "RPRT 1\n");
        assert_eq!(d.handle_rigctl("F NaN").await, "RPRT 1\n");
        assert_eq!(d.handle_rigctl("l SQL").await, "-70.0\n");
        assert_eq!(d.handle_rigctl("l").await, "-70.0\n");
        assert_eq!(d.handle_rigctl("M NFM 12500").await, "RPRT 0\n");

        // Tune refusal -> RPRT 1.
        let refuse = make_decoder("p25", false);
        assert_eq!(refuse.handle_rigctl("F 851012500").await, "RPRT 0\n"); // default cb returns true
        let (no_tune, get_freq) = cb(|_| false, 433_000_000);
        let refuse = DsdFmeDecoder::new("p25", false, no_tune, get_freq).unwrap();
        assert_eq!(refuse.handle_rigctl("F 851012500").await, "RPRT 1\n");
    }

    #[tokio::test]
    async fn rigctl_tcp_bridge_serves_connections() {
        let tuned = Arc::new(AtomicI64::new(0));
        let tuned_cb = tuned.clone();
        let on_tune: TuneCallback = Arc::new(move |f| {
            let t = tuned_cb.clone();
            Box::pin(async move {
                t.store(f, Ordering::SeqCst);
                true
            })
        });
        let get_freq: GetFreqCallback = Arc::new(|| 433_000_000);
        let ctx = Arc::new(RigctlCtx { on_tune, get_freq });
        let listener = TcpListener::bind(("127.0.0.1", 0)).await.unwrap();
        let addr = listener.local_addr().unwrap();
        let handle = tokio::spawn(rigctl_accept_loop(listener, ctx));
        let stream = TcpStream::connect(addr).await.unwrap();
        let (r, mut w) = stream.into_split();
        let mut reader = BufReader::new(r);
        let mut line = String::new();
        w.write_all(b"f\n").await.unwrap();
        reader.read_line(&mut line).await.unwrap();
        assert_eq!(line, "433000000\n");
        line.clear();
        w.write_all(b"F 433100000\n").await.unwrap();
        reader.read_line(&mut line).await.unwrap();
        assert_eq!(line, "RPRT 0\n");
        assert_eq!(tuned.load(Ordering::SeqCst), 433_100_000);
        line.clear();
        w.write_all(b"l\n").await.unwrap();
        reader.read_line(&mut line).await.unwrap();
        assert_eq!(line, "-70.0\n");
        drop(w);
        drop(reader);
        handle.abort();
        let _ = handle.await;
    }

    async fn wait_alive_for(dec: &DsdFmeDecoder, total: Duration) {
        let deadline = Instant::now() + total;
        while Instant::now() < deadline {
            assert!(dec.alive(), "decoder exited early: {}", dec.status_line());
            tokio::time::sleep(Duration::from_millis(25)).await;
        }
    }

    fn bundled_or_found_exe() -> Option<PathBuf> {
        if let Some(found) = find_dsd_fme() {
            return Some(found);
        }
        let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
        if cfg!(windows) {
            let vendor = manifest
                .parent()
                .map(|p| p.join("vendor").join("windows-dsd-fme").join("dsd-fme.exe"));
            vendor.filter(|p| p.is_file())
        } else {
            // Never fall back to the bundled Windows .exe on Linux/macOS —
            // it is not executable there and makes the integration test fail.
            let vendor = manifest
                .parent()
                .map(|p| p.join("vendor").join("linux-dsd-fme").join("dsd-fme"));
            vendor.filter(|p| p.is_file())
        }
    }

    #[tokio::test]
    async fn real_dsd_fme_starts_feeds_and_stops() {
        // Skip gracefully when the bundled decoder executable is missing.
        let Some(exe) = bundled_or_found_exe() else {
            eprintln!("[decoder test] dsd-fme.exe not found; skipping integration test");
            return;
        };
        // Ensure start() can locate it even when the test binary lives
        // somewhere the ancestor search does not cover (restore afterwards).
        static ENV_LOCK: StdMutex<()> = StdMutex::new(());
        let _guard = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        let previous = std::env::var_os("SDRSCAN_DSD_FME");
        if find_dsd_fme().is_none() {
            std::env::set_var("SDRSCAN_DSD_FME", &exe);
        }

        // 1) Plain decoder mode: spawn, feed silence + synthetic 48 kHz
        //    discriminator tone, stay alive, read voice-sized PCM, stop.
        let (on_tune, get_freq) = cb(|_| true, 433_000_000);
        let dec = DsdFmeDecoder::new("dmr", false, on_tune, get_freq).unwrap();
        dec.start().await.expect("start dsd-fme");
        assert!(dec.alive());
        assert!(dec.info()["running"].as_bool().unwrap());
        assert!(dec.info()["trunking"] == false);
        let block = 1920usize; // 20 ms of 48 kHz PCM16
        let mut phase = 0.0f64;
        for _ in 0..10 {
            let mut pcm = Vec::with_capacity(block);
            for _ in 0..block / 2 {
                let sample = (phase.sin() * 8000.0) as i16;
                phase += 2.0 * std::f64::consts::PI * 1000.0 / 48_000.0;
                pcm.extend_from_slice(&sample.to_le_bytes());
            }
            dec.feed(&pcm);
            dec.feed(&vec![0u8; block]);
        }
        wait_alive_for(&dec, Duration::from_millis(400)).await;
        let voice = dec.read_pcm16(3200).await;
        assert_eq!(voice.len(), 3200);
        assert!(dec.alive());
        let info = dec.info();
        assert_eq!(info["available"], true);
        assert_eq!(info["mode"], "dmr");
        dec.stop().await;
        assert!(!dec.alive());
        assert!(!dec.info()["running"].as_bool().unwrap());
        dec.stop().await; // idempotent

        // 2) Trunking decoder: binds the RIGCTL bridge, passes -T -U <port>,
        //    answers RIGCTL queries and forwards tune requests to the callback.
        let tuned = Arc::new(AtomicI64::new(0));
        let tuned_cb = tuned.clone();
        let on_tune: TuneCallback = Arc::new(move |f| {
            let t = tuned_cb.clone();
            Box::pin(async move {
                t.store(f, Ordering::SeqCst);
                true
            })
        });
        let get_freq: GetFreqCallback = Arc::new(|| 433_000_000);
        let tdec = DsdFmeDecoder::new("nxdn", true, on_tune, get_freq).unwrap();
        tdec.start().await.expect("start trunking dsd-fme");
        assert!(tdec.alive());
        assert!(tdec.trunking());
        let port = tdec.rigctl_port().expect("rigctl port");
        let stream = TcpStream::connect(("127.0.0.1", port)).await.unwrap();
        let (r, mut w) = stream.into_split();
        let mut reader = BufReader::new(r);
        let mut line = String::new();
        w.write_all(b"f\n").await.unwrap();
        reader.read_line(&mut line).await.unwrap();
        assert_eq!(line, "433000000\n");
        line.clear();
        w.write_all(b"F 433500000\n").await.unwrap();
        reader.read_line(&mut line).await.unwrap();
        assert_eq!(line, "RPRT 0\n");
        assert_eq!(tuned.load(Ordering::SeqCst), 433_500_000);
        for _ in 0..5 {
            tdec.feed(&vec![0u8; block]);
        }
        wait_alive_for(&tdec, Duration::from_millis(200)).await;
        let _ = tdec.read_pcm16(640).await;
        assert!(tdec.alive(), "trunking decoder exited: {}", tdec.status_line());
        tdec.stop().await;
        assert!(!tdec.alive());
        assert!(tdec.rigctl_port().is_none());

        match previous {
            Some(v) => std::env::set_var("SDRSCAN_DSD_FME", v),
            None => std::env::remove_var("SDRSCAN_DSD_FME"),
        }
    }
}
