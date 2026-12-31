// SPDX-License-Identifier: GPL-3.0-or-later
#![cfg_attr(all(windows, not(debug_assertions)), windows_subsystem = "windows")]
//! Lightweight SDR Scan server control agent.
//!
//! Runs independently of the Python/Rust server core and exposes a small HTTP
//! API (default 0.0.0.0:47392) for logs, core start/stop/restart and server
//! configuration.  It is installed together with the Windows server bundle so
//! remote clients can inspect why the core failed and recover it.

use axum::extract::{Query, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use chrono::Local;
use serde::Deserialize;
use serde_json::{json, Map, Value};
use std::collections::VecDeque;
use std::env;
use std::fs::{self, OpenOptions};
use std::io::Write as _;
use std::net::UdpSocket;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tokio::io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, Command};
use tokio::sync::mpsc;

const DEFAULT_AGENT_PORT: u16 = 47392;
const MAX_LOG_LINES: usize = 2500;

#[derive(Clone)]
struct AgentCtx {
    inner: Arc<Mutex<Inner>>,
    tx: mpsc::UnboundedSender<AgentCmd>,
    config_path: PathBuf,
    state_path: PathBuf,
    log_path: PathBuf,
}

struct Inner {
    running: bool,
    pid: Option<u32>,
    exit_code: Option<i32>,
    started_at: Option<i64>,
    last_event: String,
    log_buf: VecDeque<String>,
}

#[derive(Debug)]
enum AgentCmd {
    Start,
    Stop,
    Restart,
}

fn now_unix() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

fn home_dir() -> PathBuf {
    if let Ok(home) = env::var("SDRSCAN_HOME") {
        let trimmed = home.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    #[cfg(windows)]
    {
        if let Ok(local) = env::var("LOCALAPPDATA") {
            if !local.trim().is_empty() {
                return PathBuf::from(local).join("SdrScan");
            }
        }
    }
    let home = env::var("HOME")
        .or_else(|_| env::var("USERPROFILE"))
        .unwrap_or_else(|_| ".".to_string());
    PathBuf::from(home).join("SdrScan")
}

fn resolve_config_path() -> PathBuf {
    if let Ok(path) = env::var("SDRSCAN_CONFIG") {
        let trimmed = path.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    home_dir().join("config.json")
}

fn resolve_state_path(config_path: &Path) -> PathBuf {
    if let Ok(path) = env::var("SDRSCAN_STATE") {
        let trimmed = path.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    config_path
        .parent()
        .unwrap_or_else(|| Path::new("."))
        .join("state.json")
}

fn read_json_file(path: &Path) -> Value {
    match fs::read_to_string(path) {
        Ok(text) => serde_json::from_str::<Value>(text.trim_start_matches('\u{feff}'))
            .unwrap_or_else(|_| json!({})),
        Err(_) => json!({}),
    }
}

fn write_json_file(path: &Path, value: &Value) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    let text = serde_json::to_string_pretty(value).map_err(|e| e.to_string())?;
    let tmp = path.with_extension("json.tmp");
    fs::write(&tmp, format!("{text}\n")).map_err(|e| e.to_string())?;
    if path.exists() {
        let _ = fs::remove_file(path);
    }
    fs::rename(&tmp, path).or_else(|_| {
        fs::write(path, format!("{text}\n")).map_err(|e| e.to_string())
    })
}

fn compact_log_line(line: &str) -> String {
    line.trim_end_matches(['\r', '\n']).to_string()
}

fn level_label(token: &str) -> Option<&'static str> {
    match token {
        "TRACE" => Some("TRACE"),
        "DEBUG" => Some("DEBUG"),
        "INFO" => Some("INFO"),
        "WARN" | "WARNING" => Some("WARNING"),
        "ERROR" | "CRITICAL" | "FATAL" => Some("ERROR"),
        _ => None,
    }
}

/// Normalize a core output line into `[LEVEL] ...` instead of tagging the
/// stream as `[stderr]`: Python logging writes everything to stderr by
/// default and the Rust core also logs through eprintln!, so stream origin
/// says nothing about severity.
fn format_core_line(line: &str) -> String {
    let raw = line.trim_end_matches(['\r', '\n']);
    let trimmed = raw.trim_start();
    if trimmed.is_empty() {
        return String::new();
    }
    let tokens: Vec<&str> = trimmed.split_whitespace().take(3).collect();
    if tokens.len() == 3 && tokens[0].contains('-') && tokens[1].contains(':') {
        if let Some(label) = level_label(tokens[2]) {
            if let Some(pos) = trimmed.find(tokens[2]) {
                let rest = trimmed[pos + tokens[2].len()..].trim_start();
                if !rest.is_empty() {
                    return format!("[{label}] {rest}");
                }
            }
        }
    }
    let lower = trimmed.to_ascii_lowercase();
    let label = if raw.starts_with("  ")
        || trimmed.starts_with("Traceback")
        || trimmed.starts_with("During handling")
        || trimmed.starts_with("The above exception")
        || lower.contains("error")
        || lower.contains("panic")
        || lower.contains("fatal")
        || lower.contains("cannot bind")
    {
        "ERROR"
    } else if lower.contains("warn")
        || lower.contains("failed")
        || lower.contains("failure")
        || lower.contains("unavailable")
        || lower.contains("retrying")
        || lower.contains("timeout")
        || lower.contains("cannot ")
        || lower.contains("not found")
        || lower.contains("no free")
        || lower.contains("no device")
        || lower.contains("skipping")
    {
        "WARNING"
    } else {
        "INFO"
    };
    format!("[{label}] {trimmed}")
}

fn push_log(ctx: &AgentCtx, line: &str) {
    let text = compact_log_line(line);
    let stamp = Local::now().format("%H:%M:%S");
    let stored = format!("[{stamp}] {text}");
    {
        let mut inner = ctx.inner.lock().unwrap_or_else(|e| e.into_inner());
        if inner.log_buf.len() >= MAX_LOG_LINES {
            inner.log_buf.pop_front();
        }
        inner.log_buf.push_back(stored.clone());
    }
    if let Ok(mut file) = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&ctx.log_path)
    {
        let _ = writeln!(file, "{stored}");
    }
}

/// Older agent builds prefixed every core stderr line with `[stderr] `.
/// Normalize those legacy entries on startup so existing logs are readable
/// with level tags too.
fn migrate_legacy_stream_tags(path: &Path) {
    let Ok(text) = fs::read_to_string(path) else {
        return;
    };
    let mut changed = false;
    let mut out = String::with_capacity(text.len());
    for line in text.lines() {
        if let Some((prefix, rest)) = line.split_once("] [stderr] ") {
            out.push_str(prefix);
            out.push_str("] ");
            out.push_str(&format_core_line(rest));
            changed = true;
        } else {
            out.push_str(line);
        }
        out.push('\n');
    }
    if changed {
        let _ = fs::write(path, out);
    }
}

fn read_log_tail(ctx: &AgentCtx, lines: usize) -> Vec<String> {
    let lines = lines.clamp(1, MAX_LOG_LINES);
    if let Ok(text) = fs::read_to_string(&ctx.log_path) {
        let collected: Vec<&str> = text.lines().collect();
        let start = collected.len().saturating_sub(lines);
        let out: Vec<String> = collected[start..]
            .iter()
            .map(|s| (*s).to_string())
            .collect();
        if !out.is_empty() {
            return out;
        }
    }
    let inner = ctx.inner.lock().unwrap_or_else(|e| e.into_inner());
    let start = inner.log_buf.len().saturating_sub(lines);
    inner.log_buf.iter().skip(start).cloned().collect()
}

fn lan_address() -> Option<String> {
    let sock = UdpSocket::bind("0.0.0.0:0").ok()?;
    sock.connect("8.8.8.8:80").ok()?;
    sock.local_addr().ok().map(|a| a.ip().to_string())
}

fn select_engine(cfg: &Value) -> &'static str {
    let configured = cfg
        .get("server_engine")
        .and_then(|v| v.as_str())
        .unwrap_or("rust")
        .trim()
        .to_ascii_lowercase();
    if configured == "python" {
        "python"
    } else {
        "rust"
    }
}

fn core_executable(engine: &str) -> PathBuf {
    let dir = env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
        .unwrap_or_else(|| PathBuf::from("."));
    let preferred = if engine == "rust" {
        "sdrscan-server-rust.exe"
    } else {
        "sdrscan-server.exe"
    };
    let preferred_path = dir.join(preferred);
    if preferred_path.exists() {
        return preferred_path;
    }
    let fallback = if engine == "rust" {
        "sdrscan-server.exe"
    } else {
        "sdrscan-server-rust.exe"
    };
    let fallback_path = dir.join(fallback);
    if fallback_path.exists() {
        return fallback_path;
    }
    preferred_path
}

async fn reader_task<R: AsyncRead + Unpin>(reader: R, ctx: AgentCtx) {
    let mut lines = BufReader::new(reader).lines();
    while let Ok(Some(line)) = lines.next_line().await {
        push_log(&ctx, &format_core_line(&line));
    }
}

async fn start_core(ctx: &AgentCtx) -> Option<Child> {
    let cfg = read_json_file(&ctx.config_path);
    let engine = select_engine(&cfg);
    let exe = core_executable(engine);
    if !exe.exists() {
        let msg = format!("ядро не знайдено: {}", exe.display());
        push_log(ctx, &format!("[ERROR] {msg}"));
        let mut inner = ctx.inner.lock().unwrap_or_else(|e| e.into_inner());
        inner.running = false;
        inner.pid = None;
        inner.last_event = msg;
        return None;
    }
    push_log(ctx, &format!("[INFO] запуск ядра ({engine}) {}", exe.display()));
    let mut cmd = Command::new(&exe);
    cmd.current_dir(exe.parent().unwrap_or_else(|| Path::new(".")));
    cmd.stdin(Stdio::null());
    cmd.stdout(Stdio::piped());
    cmd.stderr(Stdio::piped());
    cmd.env("SDRSCAN_CONFIG", &ctx.config_path);
    cmd.env(
        "SDRSCAN_HOME",
        ctx.config_path
            .parent()
            .unwrap_or_else(|| Path::new(".")),
    );
    cmd.env("SDRSCAN_STATE", &ctx.state_path);
    #[cfg(windows)]
    {
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    match cmd.spawn() {
        Ok(mut child) => {
            let pid = child.id();
            if let Some(stdout) = child.stdout.take() {
                let c = ctx.clone();
                tokio::spawn(reader_task(stdout, c));
            }
            if let Some(stderr) = child.stderr.take() {
                let c = ctx.clone();
                tokio::spawn(reader_task(stderr, c));
            }
            {
                let mut inner = ctx.inner.lock().unwrap_or_else(|e| e.into_inner());
                inner.running = true;
                inner.pid = pid;
                inner.exit_code = None;
                inner.started_at = Some(now_unix());
                inner.last_event = format!("ядро запущено (pid {})", pid.unwrap_or(0));
            }
            Some(child)
        }
        Err(err) => {
            let msg = format!("не вдалося запустити ядро: {err}");
            push_log(ctx, &format!("[ERROR] {msg}"));
            let mut inner = ctx.inner.lock().unwrap_or_else(|e| e.into_inner());
            inner.running = false;
            inner.pid = None;
            inner.exit_code = None;
            inner.last_event = msg;
            None
        }
    }
}

/// Ask the core to shut down gracefully so it closes UHD/B200 sessions and
/// releases USB endpoints before the process exits.  Returns true only when
/// the local HTTP endpoint acknowledged the request.
async fn request_core_shutdown(ctx: &AgentCtx) -> bool {
    let cfg = read_json_file(&ctx.config_path);
    let port = cfg
        .get("port")
        .and_then(|v| v.as_u64())
        .filter(|p| *p > 0 && *p < 65535)
        .unwrap_or(47391) as u16;
    let attempt = async {
        let mut stream = tokio::net::TcpStream::connect(("127.0.0.1", port))
            .await
            .ok()?;
        let req = format!(
            "POST /api/system/shutdown HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
        );
        stream.write_all(req.as_bytes()).await.ok()?;
        let mut buf = [0u8; 256];
        let n = tokio::time::timeout(Duration::from_secs(2), stream.read(&mut buf))
            .await
            .ok()?
            .ok()?;
        let text = String::from_utf8_lossy(&buf[..n]);
        let first = text.lines().next().unwrap_or("");
        Some(first.starts_with("HTTP/1.1 200") || first.starts_with("HTTP/1.0 200"))
    };
    matches!(
        tokio::time::timeout(Duration::from_secs(3), attempt).await,
        Ok(Some(true))
    )
}

async fn stop_core(ctx: &AgentCtx, child: &mut Child) {
    let pid = child.id();
    push_log(ctx, &format!("[INFO] зупинка ядра (pid {})", pid.unwrap_or(0)));
    let mut exited = false;
    if request_core_shutdown(ctx).await {
        push_log(ctx, "[INFO] ядро завершується штатно");
        for _ in 0..100 {
            match child.try_wait() {
                Ok(Some(_)) => {
                    exited = true;
                    break;
                }
                _ => tokio::time::sleep(Duration::from_millis(100)).await,
            }
        }
    }
    if !exited {
        #[cfg(windows)]
        {
            if let Some(pid) = pid {
                let _ = Command::new("taskkill")
                    .args(["/F", "/T", "/PID", &pid.to_string()])
                    .stdin(Stdio::null())
                    .stdout(Stdio::null())
                    .stderr(Stdio::null())
                    .status()
                    .await;
            }
        }
        #[cfg(not(windows))]
        {
            let _ = child.kill().await;
        }
    }
    let _ = child.wait().await;
    let mut inner = ctx.inner.lock().unwrap_or_else(|e| e.into_inner());
    inner.running = false;
    inner.pid = None;
    inner.last_event = "ядро зупинено".to_string();
}

async fn supervisor(ctx: AgentCtx, mut rx: mpsc::UnboundedReceiver<AgentCmd>) {
    let mut child: Option<Child> = None;
    loop {
        if let Some(ch) = child.as_mut() {
            tokio::select! {
                cmd = rx.recv() => {
                    match cmd {
                        None => break,
                        Some(AgentCmd::Start) => {
                            if child.is_none() {
                                child = start_core(&ctx).await;
                            }
                        }
                        Some(AgentCmd::Stop) => {
                            if let Some(mut current) = child.take() {
                                stop_core(&ctx, &mut current).await;
                            }
                        }
                        Some(AgentCmd::Restart) => {
                            if let Some(mut current) = child.take() {
                                stop_core(&ctx, &mut current).await;
                            }
                            child = start_core(&ctx).await;
                        }
                    }
                }
                status = ch.wait() => {
                    let code = status.ok().and_then(|s| s.code());
                    let (level, msg) = match code {
                        Some(0) => ("INFO", "ядро завершилося (код 0)".to_string()),
                        Some(c) => ("ERROR", format!("ядро завершилося (код {c})")),
                        None => ("WARNING", "ядро завершилося".to_string()),
                    };
                    push_log(&ctx, &format!("[{level}] {msg}"));
                    let mut inner = ctx.inner.lock().unwrap_or_else(|e| e.into_inner());
                    inner.running = false;
                    inner.pid = None;
                    inner.exit_code = code;
                    inner.last_event = msg;
                    drop(inner);
                    child = None;
                }
            }
        } else {
            match rx.recv().await {
                None => break,
                Some(AgentCmd::Start) | Some(AgentCmd::Restart) => {
                    child = start_core(&ctx).await;
                }
                Some(AgentCmd::Stop) => {}
            }
        }
    }
    if let Some(mut current) = child.take() {
        stop_core(&ctx, &mut current).await;
    }
}

#[derive(Deserialize)]
struct LogQuery {
    lines: Option<usize>,
}

async fn health(State(ctx): State<AgentCtx>) -> Json<Value> {
    let cfg = read_json_file(&ctx.config_path);
    let engine = select_engine(&cfg);
    let inner = ctx.inner.lock().unwrap_or_else(|e| e.into_inner());
    let host = cfg
        .get("host")
        .and_then(|v| v.as_str())
        .unwrap_or("0.0.0.0");
    let port = cfg.get("port").and_then(|v| v.as_u64()).unwrap_or(47391);
    let agent_port = cfg
        .get("agent_port")
        .and_then(|v| v.as_u64())
        .unwrap_or(DEFAULT_AGENT_PORT as u64);
    Json(json!({
        "ok": true,
        "agent_version": env!("CARGO_PKG_VERSION"),
        "core_running": inner.running,
        "core_state": if inner.running { "running" } else if inner.exit_code.is_some() { "failed" } else { "stopped" },
        "core_pid": inner.pid,
        "exit_code": inner.exit_code,
        "started_at": inner.started_at,
        "last_event": inner.last_event,
        "engine": engine,
        "host": host,
        "port": port,
        "agent_port": agent_port,
        "config_path": ctx.config_path.to_string_lossy(),
        "log_path": ctx.log_path.to_string_lossy(),
        "lan_address": lan_address(),
    }))
}

async fn logs(State(ctx): State<AgentCtx>, Query(q): Query<LogQuery>) -> Json<Value> {
    let lines = read_log_tail(&ctx, q.lines.unwrap_or(400));
    Json(json!({
        "lines": lines,
        "path": ctx.log_path.to_string_lossy(),
    }))
}

async fn start(State(ctx): State<AgentCtx>) -> Json<Value> {
    let _ = ctx.tx.send(AgentCmd::Start);
    Json(json!({"ok": true}))
}

async fn stop(State(ctx): State<AgentCtx>) -> Json<Value> {
    let _ = ctx.tx.send(AgentCmd::Stop);
    Json(json!({"ok": true}))
}

async fn restart(State(ctx): State<AgentCtx>) -> Json<Value> {
    let _ = ctx.tx.send(AgentCmd::Restart);
    Json(json!({"ok": true}))
}

async fn get_config(State(ctx): State<AgentCtx>) -> Json<Value> {
    Json(read_json_file(&ctx.config_path))
}

async fn post_config(
    State(ctx): State<AgentCtx>,
    Json(body): Json<Value>,
) -> Response {
    let Some(patch) = body.as_object() else {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({"ok": false, "error": "JSON object expected"})),
        )
            .into_response();
    };
    let mut merged = read_json_file(&ctx.config_path);
    if !merged.is_object() {
        merged = Value::Object(Map::new());
    }
    if let Some(obj) = merged.as_object_mut() {
        for (k, v) in patch {
            obj.insert(k.clone(), v.clone());
        }
    }
    match write_json_file(&ctx.config_path, &merged) {
        Ok(()) => {
            push_log(&ctx, "[INFO] конфігурацію сервера збережено через агента");
            Json(json!({
                "ok": true,
                "config_path": ctx.config_path.to_string_lossy(),
                "restart_required": true,
            }))
            .into_response()
        }
        Err(err) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({"ok": false, "error": err})),
        )
            .into_response(),
    }
}

#[tokio::main]
async fn main() {
    let config_path = resolve_config_path();
    let state_path = resolve_state_path(&config_path);
    let log_path = config_path
        .parent()
        .unwrap_or_else(|| Path::new("."))
        .join("agent-core.log");
    if let Ok(meta) = fs::metadata(&log_path) {
        if meta.len() > 4 * 1024 * 1024 {
            let _ = fs::rename(&log_path, log_path.with_extension("log.old"));
        }
    }
    let cfg = read_json_file(&config_path);
    let core_port = cfg
        .get("port")
        .and_then(|v| v.as_u64())
        .filter(|p| *p > 0 && *p < 65535)
        .unwrap_or(47391);
    let default_agent_port = core_port.saturating_add(1).max(1);
    let port = cfg
        .get("agent_port")
        .and_then(|v| v.as_u64())
        .filter(|p| *p > 0 && *p < 65536)
        .unwrap_or(default_agent_port) as u16;
    let inner = Arc::new(Mutex::new(Inner {
        running: false,
        pid: None,
        exit_code: None,
        started_at: None,
        last_event: "агент запущено".to_string(),
        log_buf: VecDeque::new(),
    }));
    let (tx, rx) = mpsc::unbounded_channel();
    migrate_legacy_stream_tags(&log_path);
    let ctx = AgentCtx {
        inner,
        tx,
        config_path,
        state_path,
        log_path,
    };
    push_log(&ctx, &format!("[INFO] агент запущено на порту {port}"));
    tokio::spawn(supervisor(ctx.clone(), rx));
    let auto_start = cfg
        .get("agent_auto_start_core")
        .and_then(|v| v.as_bool())
        .unwrap_or(true);
    if auto_start {
        let _ = ctx.tx.send(AgentCmd::Start);
    }
    let app = Router::new()
        .route("/agent/health", get(health))
        .route("/agent/logs", get(logs))
        .route("/agent/start", post(start))
        .route("/agent/stop", post(stop))
        .route("/agent/restart", post(restart))
        .route("/agent/config", get(get_config).post(post_config))
        .with_state(ctx.clone());
    let bind = format!("0.0.0.0:{port}");
    let listener = match tokio::net::TcpListener::bind(&bind).await {
        Ok(listener) => listener,
        Err(err) => {
            eprintln!("[agent] cannot bind {bind}: {err}");
            std::process::exit(1);
        }
    };
    eprintln!("[agent] listening on {bind}");
    // Keep the agent alive across ctrl-c; it is started as a daemon by the installer.
    let _ = tokio::time::sleep(Duration::from_millis(50)).await;
    let _ = axum::serve(listener, app).await;
}

#[cfg(test)]
mod log_format_tests {
    use super::format_core_line;

    #[test]
    fn python_logs_map_to_levels() {
        assert_eq!(
            format_core_line("2026-12-28 19:53:41,849 WARNING app.tuners.fobos: filter failed"),
            "[WARNING] app.tuners.fobos: filter failed"
        );
        assert_eq!(
            format_core_line("2026-12-28 19:53:41,706 INFO    sdrscan: server on 0.0.0.0:47391"),
            "[INFO] sdrscan: server on 0.0.0.0:47391"
        );
        assert_eq!(
            format_core_line("2026-12-28 19:53:41,706 ERROR   app.scan: boom"),
            "[ERROR] app.scan: boom"
        );
    }

    #[test]
    fn rust_and_raw_lines_use_heuristics() {
        assert_eq!(format_core_line("[fobos] connected to Fobos SDR"), "[INFO] [fobos] connected to Fobos SDR");
        assert_eq!(
            format_core_line("[fobos] open failed: No Fobos SDR device found"),
            "[WARNING] [fobos] open failed: No Fobos SDR device found"
        );
        assert_eq!(
            format_core_line("[server] error: Address already in use"),
            "[ERROR] [server] error: Address already in use"
        );
        assert_eq!(format_core_line("Traceback (most recent call last):"), "[ERROR] Traceback (most recent call last):");
        assert_eq!(format_core_line("  File \"main.py\", line 1"), "[ERROR] File \"main.py\", line 1");
    }
}
