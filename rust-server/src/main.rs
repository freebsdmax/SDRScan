// SPDX-License-Identifier: GPL-3.0-or-later
//! SDR Scan server (Rust port) — REST API + WebSocket stream.
#![recursion_limit = "512"]
mod analysis;
mod config;
mod decoder;
mod hub;
mod iq;
mod models;
mod prof;
mod recorder;
mod scan;
mod storage;
mod sysmon;
mod tuners;
mod updater;
mod uvd;
mod wideband;

use axum::extract::ws::{Message, WebSocket, WebSocketUpgrade};
use axum::extract::{ConnectInfo, Path as AxPath, Query, State};
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::{delete, get, post};
use axum::{Json, Router};
use base64::Engine as _;
use chrono::{DateTime, Utc};
use futures_util::{SinkExt, StreamExt};
use hub::Hub;
use scan::{json_bool, json_f64, json_u64, value_to_string, Engine};
use serde_json::{json, Map, Value};
use std::collections::HashMap;
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::io::{AsyncReadExt, AsyncWriteExt};

const VERSION: &str = "0.2.6f";

#[derive(Clone)]
struct AppState {
    cfg: Arc<config::Config>,
    storage: Arc<storage::Storage>,
    hub: Arc<Hub>,
    engine: Arc<Engine>,
    updater: Arc<updater::Updater>,
    started_at: Instant,
    device_driver: Arc<String>,
    shutdown: tokio::sync::watch::Sender<bool>,
}

type ApiResult = Result<Json<Value>, (StatusCode, Json<Value>)>;

fn http_err(code: StatusCode, detail: &str) -> (StatusCode, Json<Value>) {
    (code, Json(json!({"detail": detail})))
}

fn not_implemented(what: &str) -> Response {
    (StatusCode::NOT_IMPLEMENTED, Json(json!({"detail": format!("{what} is not implemented in the Rust test build yet")}))).into_response()
}

// ---------------------------------------------------------------------------
// profile helpers
// ---------------------------------------------------------------------------
fn load_profile(cfg: &config::Config) -> models::ScanProfile {
    if let Ok(text) = std::fs::read_to_string(&cfg.profile_path) {
        if let Ok(v) = serde_json::from_str::<Value>(&text) {
            match models::ScanProfile::from_value(&v) {
                Ok(p) => return p,
                Err(e) => eprintln!("[profile] invalid {}: {e}; using default", cfg.profile_path.display()),
            }
        }
    }
    let p = models::ScanProfile::default();
    save_profile(cfg, &p);
    p
}

fn save_profile(cfg: &config::Config, p: &models::ScanProfile) {
    let _ = std::fs::create_dir_all(&cfg.data_dir);
    if let Ok(text) = serde_json::to_string_pretty(&p.to_json()) {
        if let Err(e) = std::fs::write(&cfg.profile_path, text) {
            eprintln!("[profile] cannot save profile: {e}");
        }
    }
}

// ---------------------------------------------------------------------------
// REST handlers
// ---------------------------------------------------------------------------
async fn health(State(st): State<AppState>) -> Json<Value> {
    let info = st.engine.device.info();
    let devices = st.engine.devices_json().await;
    Json(json!({
        "ok": true,
        "version": VERSION,
        "uptime_s": st.started_at.elapsed().as_secs(),
        "backend": *st.device_driver,
        "device": info,
        "devices": devices,
        "clients": st.hub.online(),
        "recordings": st.storage.count(),
        "engine": st.engine.snapshot().await.get("state").cloned().unwrap_or(json!("idle")),
    }))
}

async fn shutdown_core(
    ConnectInfo(addr): ConnectInfo<SocketAddr>,
    State(st): State<AppState>,
) -> Response {
    if !addr.ip().is_loopback() {
        return (StatusCode::FORBIDDEN, Json(json!({"detail": "loopback only"}))).into_response();
    }
    let _ = st.shutdown.send(true);
    Json(json!({"ok": true})).into_response()
}

async fn system_stats() -> Json<Value> {
    // The first snapshot warms up ~200 ms and later ones enumerate processes;
    // keep that off the async runtime workers.
    match tokio::task::spawn_blocking(sysmon::snapshot).await {
        Ok(value) => Json(value),
        Err(_) => Json(json!({
            "ts": Utc::now().timestamp_millis(),
            "hostname": "",
            "os": if cfg!(windows) { "windows" } else { "linux" },
            "cpu_count": std::thread::available_parallelism().map(|n| n.get()).unwrap_or(1),
            "cpu_percent": 0.0,
            "mem_total": 0,
            "mem_used": 0,
            "mem_percent": 0.0,
            "net_rx_mbps": 0.0,
            "net_tx_mbps": 0.0,
            "disk_read_mbps": 0.0,
            "disk_write_mbps": 0.0,
            "processes": [],
        })),
    }
}

async fn update_check(State(st): State<AppState>) -> ApiResult {
    let up = st.updater.clone();
    match tokio::task::spawn_blocking(move || up.check()).await {
        Ok(Ok(value)) => Ok(Json(value)),
        Ok(Err(err)) => Err(http_err(StatusCode::BAD_GATEWAY, &err)),
        Err(_) => Err(http_err(
            StatusCode::INTERNAL_SERVER_ERROR,
            "не вдалося перевірити оновлення",
        )),
    }
}

async fn update_status(State(st): State<AppState>) -> Json<Value> {
    Json(st.updater.get_status())
}

async fn update_start(State(st): State<AppState>, Json(body): Json<Value>) -> ApiResult {
    let channel = body
        .get("channel")
        .and_then(|v| v.as_str())
        .unwrap_or("stable")
        .trim()
        .to_lowercase();
    if channel != "stable" && channel != "beta" {
        return Err(http_err(
            StatusCode::BAD_REQUEST,
            "channel must be 'stable' or 'beta'",
        ));
    }
    let version = body
        .get("version")
        .and_then(|v| v.as_str())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string);
    match st.updater.start(&channel, version) {
        Ok(status) => Ok(Json(status)),
        Err(err) => Err(http_err(StatusCode::CONFLICT, &err)),
    }
}

async fn status(State(st): State<AppState>) -> Json<Value> {
    Json(st.engine.snapshot().await)
}

async fn uvd_status(State(st): State<AppState>) -> Json<Value> {
    Json(st.engine.snapshot().await.get("uvd").cloned().unwrap_or(Value::Null))
}

async fn sdrs(State(st): State<AppState>) -> Json<Value> {
    Json(Value::Array(st.engine.devices_json().await))
}

async fn clients(State(st): State<AppState>) -> Json<Value> {
    Json(Value::Array(st.hub.clients_json()))
}

fn mock_settings_json(cfg: &config::MockSettings) -> Value {
    json!({
        "folder": cfg.folder,
        "stations": cfg.stations,
        "modulation": cfg.modulation,
        "snr_db": cfg.snr_db,
        "seed": cfg.seed,
        "subdirs": cfg.subdirs,
        "hop": cfg.hop,
    })
}

async fn mock_config_get(State(st): State<AppState>) -> Json<Value> {
    let cfg = st.cfg.mock_settings();
    let status = st.engine.device.mock_status().unwrap_or_else(|| json!({"active": false}));
    Json(json!({"ok": true, "settings": mock_settings_json(&cfg), "status": status}))
}

async fn mock_config_post(
    State(st): State<AppState>,
    body: Result<Json<Value>, axum::extract::rejection::JsonRejection>,
) -> ApiResult {
    let Json(value) = body.map_err(|e| http_err(StatusCode::BAD_REQUEST, &format!("invalid JSON: {e}")))?;
    let Some(map) = value.as_object() else {
        return Err(http_err(StatusCode::BAD_REQUEST, "JSON object expected"));
    };
    let saved = st
        .cfg
        .save_mock_settings(map)
        .map_err(|e| http_err(StatusCode::BAD_REQUEST, &e))?;
    let status = st
        .engine
        .device
        .apply_mock_settings(saved.clone())
        .unwrap_or_else(|| json!({"active": false}));
    Ok(Json(json!({"ok": true, "settings": mock_settings_json(&saved), "status": status})))
}

async fn mock_reshuffle(State(st): State<AppState>) -> ApiResult {
    match st.engine.device.reshuffle_mock() {
        Some(status) => Ok(Json(json!({"ok": true, "status": status}))),
        None => Err(http_err(StatusCode::BAD_REQUEST, "mock backend is not active")),
    }
}

async fn get_profile(State(st): State<AppState>) -> Json<Value> {
    Json(st.engine.profile().to_json())
}

async fn set_profile(State(st): State<AppState>, Json(body): Json<Value>) -> ApiResult {
    let profile = models::ScanProfile::from_value(&body)
        .map_err(|e| http_err(StatusCode::UNPROCESSABLE_ENTITY, &e))?;
    let val = profile.to_json();
    st.engine.set_profile(profile).await;
    save_profile(&st.cfg, &st.engine.profile());
    st.hub.publish_json(&json!({"type": "profile", "profile": val}));
    Ok(Json(val))
}

async fn list_recordings(State(st): State<AppState>, Query(q): Query<HashMap<String, String>>) -> ApiResult {
    let mut since_ms: i64 = q.get("since_ms").and_then(|s| s.parse().ok()).unwrap_or(0);
    if let Some(since) = q.get("since") {
        match DateTime::parse_from_rfc3339(&since.replace('Z', "+00:00")) {
            Ok(d) => since_ms = d.timestamp_millis(),
            Err(_) => return Err(http_err(StatusCode::BAD_REQUEST, "invalid 'since' timestamp")),
        }
    }
    let limit: i64 = q.get("limit").and_then(|s| s.parse().ok()).unwrap_or(200);
    let rows = st.storage.list(if since_ms != 0 { Some(since_ms) } else { None }, limit);
    Ok(Json(Value::Array(rows.iter().map(|r| r.public_value()).collect())))
}

async fn get_recording(State(st): State<AppState>, AxPath(id): AxPath<String>) -> ApiResult {
    match st.storage.get(&id) {
        Some(r) => Ok(Json(r.public_value())),
        None => Err(http_err(StatusCode::NOT_FOUND, "recording not found")),
    }
}

async fn delete_recording(State(st): State<AppState>, AxPath(id): AxPath<String>) -> ApiResult {
    if st.storage.delete(&id) {
        Ok(Json(json!({"deleted": id})))
    } else {
        Err(http_err(StatusCode::NOT_FOUND, "recording not found"))
    }
}

fn serve_audio(path: &std::path::Path, headers: &HeaderMap) -> Response {
    let Ok(meta) = std::fs::metadata(path) else {
        return (StatusCode::NOT_FOUND, Json(json!({"detail": "audio file missing"}))).into_response();
    };
    let size = meta.len();
    let filename = path.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
    let rng = headers.get("range").and_then(|v| v.to_str().ok());
    if let Some(rng) = rng {
        let spec = rng.split('=').nth(1).unwrap_or("");
        let mut parts = spec.splitn(2, '-');
        let start_s = parts.next().unwrap_or("");
        let end_s = parts.next().unwrap_or("");
        let start = if start_s.is_empty() { 0 } else { start_s.parse::<u64>().unwrap_or(u64::MAX) };
        let end = if end_s.is_empty() { size.saturating_sub(1) } else { end_s.parse::<u64>().unwrap_or(u64::MAX) };
        let end = end.min(size.saturating_sub(1));
        if start > end || start >= size {
            return (StatusCode::RANGE_NOT_SATISFIABLE, Json(json!({"detail": "invalid range"}))).into_response();
        }
        let len = (end - start + 1) as usize;
        let data = (|| -> std::io::Result<Vec<u8>> {
            use std::io::{Read, Seek, SeekFrom};
            let mut f = std::fs::File::open(path)?;
            f.seek(SeekFrom::Start(start))?;
            let mut buf = vec![0u8; len];
            f.read_exact(&mut buf)?;
            Ok(buf)
        })();
        return match data {
            Ok(data) => (
                StatusCode::PARTIAL_CONTENT,
                [
                    (header::CONTENT_TYPE, "audio/wav".to_string()),
                    (header::CONTENT_RANGE, format!("bytes {start}-{end}/{size}")),
                    (header::ACCEPT_RANGES, "bytes".to_string()),
                    (header::CONTENT_LENGTH, data.len().to_string()),
                ],
                data,
            ).into_response(),
            Err(_) => (StatusCode::INTERNAL_SERVER_ERROR, "cannot read audio").into_response(),
        };
    }
    let rng_unused: Option<&str> = rng;
    let _ = rng_unused;
    match std::fs::read(path) {
        Ok(data) => (
            StatusCode::OK,
            [
                (header::CONTENT_TYPE, "audio/wav".to_string()),
                (header::CONTENT_DISPOSITION, format!("attachment; filename=\"{filename}\"")),
                (header::ACCEPT_RANGES, "bytes".to_string()),
            ],
            data,
        ).into_response(),
        Err(_) => (StatusCode::INTERNAL_SERVER_ERROR, "cannot read audio").into_response(),
    }
}

async fn recording_audio(State(st): State<AppState>, AxPath(id): AxPath<String>, headers: HeaderMap) -> Response {
    match st.storage.get(&id) {
        Some(r) => serve_audio(std::path::Path::new(&r.path), &headers),
        None => (StatusCode::NOT_FOUND, Json(json!({"detail": "recording not found"}))).into_response(),
    }
}

// -- IQ API ---------------------------------------------------------------
fn iq_query_422(key: &str) -> Response {
    (
        StatusCode::UNPROCESSABLE_ENTITY,
        Json(json!({
            "detail": [{
                "type": "float_parsing",
                "loc": ["query", key],
                "msg": "Input should be a valid number",
            }]
        })),
    )
        .into_response()
}

fn iq_query_f64(q: &HashMap<String, String>, key: &str, default: f64) -> Result<f64, Response> {
    match q.get(key) {
        None => Ok(default),
        Some(raw) => {
            let t = raw.trim();
            if t.is_empty() {
                return Err(iq_query_422(key));
            }
            t.parse::<f64>().map_err(|_| iq_query_422(key))
        }
    }
}

fn iq_query_i64(q: &HashMap<String, String>, key: &str, default: i64) -> Result<i64, Response> {
    match q.get(key) {
        None => Ok(default),
        Some(raw) => raw.trim().parse::<i64>().map_err(|_| iq_query_422(key)),
    }
}

fn iq_query_bool(q: &HashMap<String, String>, key: &str, default: bool) -> Result<bool, Response> {
    match q.get(key) {
        None => Ok(default),
        Some(raw) => match raw.trim().to_lowercase().as_str() {
            "1" | "true" | "t" | "yes" | "y" | "on" => Ok(true),
            "0" | "false" | "f" | "no" | "n" | "off" => Ok(false),
            _ => Err(iq_query_422(key)),
        },
    }
}

fn iq_error_response(e: iq::IqError) -> Response {
    let code = if e.status_code() == 404 {
        StatusCode::NOT_FOUND
    } else {
        StatusCode::BAD_REQUEST
    };
    (code, Json(json!({"detail": e.detail()}))).into_response()
}

fn iq_not_found() -> Response {
    (
        StatusCode::NOT_FOUND,
        Json(json!({"detail": "IQ session not found"})),
    )
        .into_response()
}

async fn iq_record_start(
    State(st): State<AppState>,
    Query(q): Query<HashMap<String, String>>,
) -> Response {
    let seconds = match q.get("seconds") {
        None => None,
        Some(raw) => {
            let t = raw.trim();
            if t.is_empty() {
                return iq_query_422("seconds");
            }
            match t.parse::<f64>() {
                Ok(v) => Some(v),
                Err(_) => return iq_query_422("seconds"),
            }
        }
    };
    let mut selected: Vec<String> = Vec::new();
    if let Some(raw) = q.get("device_ids") {
        selected.extend(
            raw.split(',')
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty()),
        );
    }
    if let Some(raw) = q.get("device_id") {
        let id = raw.trim();
        if !id.is_empty() {
            selected.push(id.to_string());
        }
    }
    let device_ids = if selected.is_empty() {
        None
    } else {
        Some(selected)
    };
    match st
        .engine
        .start_iq_recordings_for(seconds, device_ids)
        .await
    {
        Ok(info) => Json(info).into_response(),
        Err(e) => iq_error_response(e),
    }
}

async fn iq_record_devices(State(st): State<AppState>) -> Json<Value> {
    Json(json!({"devices": st.engine.iq_record_devices()}))
}

async fn iq_record_stop(State(st): State<AppState>) -> Json<Value> {
    let metas = st.engine.stop_iq_recordings().await;
    let first = metas.first().cloned();
    let stopped = !metas.is_empty();
    Json(json!({"stopped": stopped, "recording": first, "recordings": metas}))
}

async fn iq_record_status(State(st): State<AppState>) -> Json<Value> {
    Json(st.engine.iq_recording_status().await)
}

async fn iq_recordings(State(st): State<AppState>) -> Json<Value> {
    let dir = st.cfg.iq_recordings_dir();
    Json(Value::Array(iq::list_recordings(&st.cfg.data_dir, Some(dir.as_path()))))
}

async fn iq_recordings_dir_get(State(st): State<AppState>) -> Json<Value> {
    let custom = st.cfg.raw_value("iq_recordings_dir").map(|v| !value_to_string(&v).trim().is_empty()).unwrap_or(false);
    Json(json!({"path": st.cfg.iq_recordings_dir().to_string_lossy(), "custom": custom}))
}

async fn iq_recordings_dir_set(
    State(st): State<AppState>,
    Query(q): Query<HashMap<String, String>>,
) -> Response {
    if st
        .engine
        .iq_recording_status()
        .await
        .get("active")
        .and_then(|v| v.as_bool())
        == Some(true)
    {
        return (
            StatusCode::CONFLICT,
            Json(json!({"detail": "Спочатку зупиніть запис IQ"})),
        )
            .into_response();
    }
    let path = q.get("path").cloned().unwrap_or_default();
    match st.cfg.save_iq_recordings_dir(&path) {
        Ok(resolved) => Json(json!({
            "path": resolved.to_string_lossy(),
            "custom": !path.trim().is_empty()
        }))
        .into_response(),
        Err(e) => (StatusCode::BAD_REQUEST, Json(json!({"detail": e}))).into_response(),
    }
}

async fn iq_recording_open(
    State(st): State<AppState>,
    AxPath(rec_id): AxPath<String>,
) -> Response {
    let dir = st.cfg.iq_recordings_dir();
    match iq::open_recording(&st.cfg.data_dir, &rec_id, Some(dir.as_path())) {
        Ok(sess) => Json(sess.to_json()).into_response(),
        Err(e) => iq_error_response(e),
    }
}

async fn iq_recording_upload(
    State(st): State<AppState>,
    Query(q): Query<HashMap<String, String>>,
    req: axum::extract::Request,
) -> Response {
    let name = q.get("name").cloned().unwrap_or_else(|| "recording.cu8".to_string());
    let requested_id = q.get("id").cloned().unwrap_or_default();
    let sample_rate = match iq_query_f64(&q, "sample_rate", 2_400_000.0) {
        Ok(v) if v >= 8000.0 => v,
        Ok(_) => return iq_query_422("sample_rate"),
        Err(r) => return r,
    };
    let center_freq = match iq_query_f64(&q, "center_freq", 0.0) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let offset_hz = match iq_query_f64(&q, "offset_hz", 0.0) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let bandwidth_hz = match iq_query_f64(&q, "bandwidth_hz", 0.0) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let fft = match iq_query_i64(&q, "fft", 1024) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let avg = match iq_query_i64(&q, "avg", 8) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let flatten = match iq_query_bool(&q, "flatten", false) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let mode = q
        .get("mode")
        .map(|s| s.trim().to_lowercase())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "nfm".to_string());
    let created_at = q
        .get("created_at")
        .cloned()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Micros, true));
    let device_id = q.get("device_id").cloned().unwrap_or_default();
    let device_name = q.get("device_name").cloned().unwrap_or_default();
    let dir = st.cfg.iq_recordings_dir();
    let target = match iq::prepare_recording_import(
        &st.cfg.data_dir,
        Some(dir.as_path()),
        &name,
        &requested_id,
    ) {
        Ok(t) => t,
        Err(e) => return iq_error_response(e),
    };
    let result: Result<Value, (StatusCode, String)> = async {
        let mut file = tokio::fs::File::create(&target.tmp_path)
            .await
            .map_err(|e| (StatusCode::BAD_REQUEST, e.to_string()))?;
        let mut stream = req.into_body().into_data_stream();
        let mut total: u64 = 0;
        while let Some(item) = stream.next().await {
            let bytes = item.map_err(|e| (StatusCode::BAD_REQUEST, e.to_string()))?;
            if bytes.is_empty() {
                continue;
            }
            total += bytes.len() as u64;
            if total > iq::MAX_UPLOAD_BYTES {
                return Err((StatusCode::PAYLOAD_TOO_LARGE, "IQ file is too large".to_string()));
            }
            file.write_all(&bytes)
                .await
                .map_err(|e| (StatusCode::BAD_REQUEST, e.to_string()))?;
        }
        file.flush()
            .await
            .map_err(|e| (StatusCode::BAD_REQUEST, e.to_string()))?;
        drop(file);
        if total < 32 {
            return Err((StatusCode::BAD_REQUEST, "empty IQ file".to_string()));
        }
        tokio::fs::rename(&target.tmp_path, &target.final_path)
            .await
            .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        let samples = total / 2;
        let duration_s = samples as f64 / sample_rate;
        let meta = json!({
            "id": target.id,
            "name": target.file_name,
            "file": target.file_name,
            "format": "cu8",
            "sample_rate": sample_rate,
            "center_freq": center_freq,
            "freq_low_hz": center_freq - sample_rate / 2.0,
            "freq_high_hz": center_freq + sample_rate / 2.0,
            "mode": mode,
            "offset_hz": offset_hz,
            "bandwidth_hz": bandwidth_hz,
            "fft": fft,
            "avg": avg,
            "flatten": flatten,
            "flatten_ver": 2,
            "samples": samples,
            "size_bytes": total,
            "duration_s": duration_s,
            "created_at": created_at,
            "device_id": device_id,
            "device_name": device_name,
        });
        let text = serde_json::to_string_pretty(&meta)
            .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        tokio::fs::write(&target.meta_path, format!("{text}\n"))
            .await
            .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        Ok(meta)
    }
    .await;
    match result {
        Ok(meta) => Json(meta).into_response(),
        Err((code, msg)) => {
            let _ = tokio::fs::remove_file(&target.tmp_path).await;
            (code, Json(json!({"detail": msg}))).into_response()
        }
    }
}

async fn iq_recording_file(
    State(st): State<AppState>,
    AxPath(rec_id): AxPath<String>,
) -> Response {
    let dir = st.cfg.iq_recordings_dir();
    let path = match iq::recording_file_path(&st.cfg.data_dir, &rec_id, Some(dir.as_path())) {
        Ok(p) => p,
        Err(e) => return iq_error_response(e),
    };
    let mut file = match tokio::fs::File::open(&path).await {
        Ok(f) => f,
        Err(_) => {
            return (
                StatusCode::NOT_FOUND,
                Json(json!({"detail": "IQ recording file not found"})),
            )
                .into_response();
        }
    };
    let meta = match file.metadata().await {
        Ok(m) => m,
        Err(_) => {
            return (
                StatusCode::INTERNAL_SERVER_ERROR,
                Json(json!({"detail": "cannot stat IQ recording"})),
            )
                .into_response();
        }
    };
    let name = path
        .file_name()
        .map(|s| s.to_string_lossy().replace(['"', '\\', '/', '\r', '\n'], "_"))
        .unwrap_or_else(|| "recording.cu8".to_string());
    let stream = futures_util::stream::unfold(file, |mut file| async move {
        let mut buf = vec![0u8; 256 * 1024];
        match file.read(&mut buf).await {
            Ok(0) => None,
            Ok(n) => {
                buf.truncate(n);
                Some((Ok::<_, std::io::Error>(axum::body::Bytes::from(buf)), file))
            }
            Err(e) => Some((Err(e), file)),
        }
    });
    let mut response = Response::new(axum::body::Body::from_stream(stream));
    let headers = response.headers_mut();
    headers.insert(header::CONTENT_TYPE, "application/octet-stream".parse().unwrap());
    headers.insert(header::CONTENT_LENGTH, meta.len().to_string().parse().unwrap());
    headers.insert(
        header::CONTENT_DISPOSITION,
        format!("attachment; filename=\"{name}\"").parse().unwrap_or_else(|_| "attachment".parse().unwrap()),
    );
    headers.insert(header::CACHE_CONTROL, "no-store".parse().unwrap());
    response
}

async fn iq_recording_delete(
    State(st): State<AppState>,
    AxPath(rec_id): AxPath<String>,
) -> Response {
    let dir = st.cfg.iq_recordings_dir();
    match iq::delete_recording(&st.cfg.data_dir, &rec_id, Some(dir.as_path())) {
        Ok(true) => Json(json!({"deleted": rec_id})).into_response(),
        Ok(false) => (
            StatusCode::NOT_FOUND,
            Json(json!({"detail": "IQ recording not found"})),
        )
            .into_response(),
        Err(e) => iq_error_response(e),
    }
}

async fn iq_open(
    State(st): State<AppState>,
    Query(q): Query<HashMap<String, String>>,
    req: axum::extract::Request,
) -> Response {
    let name = q.get("name").cloned().unwrap_or_else(|| "capture.iq".to_string());
    let format = q.get("format").cloned().unwrap_or_else(|| "auto".to_string());
    let sample_rate = match iq_query_i64(&q, "sample_rate", 2_400_000) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let center_freq = match iq_query_f64(&q, "center_freq", 0.0) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let (token, path) = iq::new_upload_path(&st.cfg.data_dir, &name);
    let result: Result<Arc<iq::IqFile>, (StatusCode, String)> = async {
        let mut file = tokio::fs::File::create(&path)
            .await
            .map_err(|e| (StatusCode::BAD_REQUEST, e.to_string()))?;
        let mut stream = req.into_body().into_data_stream();
        let mut total: u64 = 0;
        while let Some(item) = stream.next().await {
            let bytes = item.map_err(|e| (StatusCode::BAD_REQUEST, e.to_string()))?;
            if bytes.is_empty() {
                continue;
            }
            total += bytes.len() as u64;
            if total > iq::MAX_UPLOAD_BYTES {
                return Err((StatusCode::PAYLOAD_TOO_LARGE, "IQ file is too large".to_string()));
            }
            file.write_all(&bytes)
                .await
                .map_err(|e| (StatusCode::BAD_REQUEST, e.to_string()))?;
        }
        file.flush()
            .await
            .map_err(|e| (StatusCode::BAD_REQUEST, e.to_string()))?;
        drop(file);
        if total == 0 {
            return Err((StatusCode::BAD_REQUEST, "empty IQ file".to_string()));
        }
        iq::register_upload(&token, &path, &name, &format, sample_rate, center_freq).map_err(|e| {
            let code = if e.status_code() == 404 {
                StatusCode::NOT_FOUND
            } else {
                StatusCode::BAD_REQUEST
            };
            (code, e.detail().to_string())
        })
    }
    .await;
    match result {
        Ok(sess) => {
            eprintln!(
                "[iq] IQ opened: {} ({}, {:.3} MS/s, {:.2} s, center={:.6} MHz)",
                sess.name,
                sess.format,
                sess.sample_rate / 1e6,
                sess.duration_s(),
                sess.center_freq / 1e6
            );
            Json(sess.to_json()).into_response()
        }
        Err((code, detail)) => {
            let _ = std::fs::remove_file(&path);
            (code, Json(json!({"detail": detail}))).into_response()
        }
    }
}

async fn iq_info(AxPath(iq_id): AxPath<String>) -> Response {
    match iq::get_session(&iq_id) {
        Some(sess) => Json(sess.to_json()).into_response(),
        None => iq_not_found(),
    }
}

async fn iq_close(AxPath(iq_id): AxPath<String>) -> Response {
    if iq::close_session(&iq_id) {
        Json(json!({"closed": iq_id})).into_response()
    } else {
        iq_not_found()
    }
}

async fn iq_spectrum(
    AxPath(iq_id): AxPath<String>,
    Query(q): Query<HashMap<String, String>>,
) -> Response {
    let time = match iq_query_f64(&q, "time", 0.0) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let fft = match iq_query_i64(&q, "fft", 1024) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let avg = match iq_query_i64(&q, "avg", iq::DEFAULT_WATERFALL_AVG) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let flatten = match iq_query_bool(&q, "flatten", false) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let Some(sess) = iq::get_session(&iq_id) else {
        return iq_not_found();
    };
    match iq::spectrum_frame(&sess, time, fft, avg, flatten) {
        Ok(v) => Json(v).into_response(),
        Err(e) => iq_error_response(e),
    }
}

async fn iq_waterfall(
    AxPath(iq_id): AxPath<String>,
    Query(q): Query<HashMap<String, String>>,
) -> Response {
    let rows = match iq_query_i64(&q, "rows", 256) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let fft = match iq_query_i64(&q, "fft", 1024) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let avg = match iq_query_i64(&q, "avg", iq::DEFAULT_WATERFALL_AVG) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let flatten = match iq_query_bool(&q, "flatten", false) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let Some(sess) = iq::get_session(&iq_id) else {
        return iq_not_found();
    };
    match iq::waterfall_frame(&sess, rows, fft, avg, flatten) {
        Ok(v) => Json(v).into_response(),
        Err(e) => iq_error_response(e),
    }
}

async fn iq_audio(
    AxPath(iq_id): AxPath<String>,
    Query(q): Query<HashMap<String, String>>,
) -> Response {
    let start = match iq_query_f64(&q, "start", 0.0) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let duration = match iq_query_f64(&q, "duration", 1.0) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let offset = match iq_query_f64(&q, "offset", 0.0) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let mode = q.get("mode").cloned().unwrap_or_else(|| "nfm".to_string());
    let bw: Option<f64> = match q.get("bw") {
        None => None,
        Some(raw) => {
            let t = raw.trim();
            if t.is_empty() {
                return iq_query_422("bw");
            }
            match t.parse::<f64>() {
                Ok(v) => Some(v),
                Err(_) => return iq_query_422("bw"),
            }
        }
    };
    let Some(sess) = iq::get_session(&iq_id) else {
        return iq_not_found();
    };
    let result = if iq::is_digital_mode(&mode) {
        iq::demod_chunk_digital(&sess, start, duration, offset, &mode, bw).await
    } else {
        iq::demod_chunk(&sess, start, duration, offset, &mode, bw)
    };
    match result {
        Ok(pcm) => {
            let samples = pcm.len() / 2;
            Response::builder()
                .status(StatusCode::OK)
                .header(header::CONTENT_TYPE, "application/octet-stream")
                .header("X-Audio-Sample-Rate", iq::OUTPUT_SR.to_string())
                .header("X-Audio-Samples", samples.to_string())
                .header(header::CACHE_CONTROL, "no-store")
                .body(axum::body::Body::from(pcm))
                .unwrap_or_else(|_| {
                    (StatusCode::INTERNAL_SERVER_ERROR, "cannot build response").into_response()
                })
        }
        Err(e) => iq_error_response(e),
    }
}

async fn iq_scan(
    AxPath(iq_id): AxPath<String>,
    Query(q): Query<HashMap<String, String>>,
) -> Response {
    let fft = match iq_query_i64(&q, "fft", 4096) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let threshold_db = match iq_query_f64(&q, "threshold_db", 10.0) {
        Ok(v) => v,
        Err(r) => return r,
    };
    let Some(sess) = iq::get_session(&iq_id) else {
        return iq_not_found();
    };
    match iq::scan_file(&sess, fft, threshold_db) {
        Ok(v) => Json(v).into_response(),
        Err(e) => iq_error_response(e),
    }
}

async fn root_removed() -> Response {
    (
        StatusCode::GONE,
        [
            (header::CONTENT_TYPE, "text/plain; charset=utf-8".to_string()),
            (header::CACHE_CONTROL, "no-store".to_string()),
            (header::HeaderName::from_static("clear-site-data"), "\"cache\", \"storage\"".to_string()),
        ],
        "SDR Scan: web interface removed. Use the native client.",
    ).into_response()
}

async fn sw_cleanup() -> Response {
    (
        StatusCode::OK,
        [
            (header::CONTENT_TYPE, "application/javascript".to_string()),
            (header::CACHE_CONTROL, "no-store, max-age=0".to_string()),
            (header::HeaderName::from_static("clear-site-data"), "\"cache\", \"storage\"".to_string()),
        ],
        "self.addEventListener('install',()=>self.skipWaiting());self.addEventListener('activate',e=>{e.waitUntil((async()=>{for(const k of await caches.keys())await caches.delete(k);await self.registration.unregister();})());});",
    ).into_response()
}

// ---------------------------------------------------------------------------
// WebSocket
// ---------------------------------------------------------------------------
async fn ws_handler(ws: WebSocketUpgrade, State(st): State<AppState>, ConnectInfo(addr): ConnectInfo<SocketAddr>) -> Response {
    ws.on_upgrade(move |socket| ws_connection(socket, st, addr))
}

async fn ws_connection(socket: WebSocket, st: AppState, addr: SocketAddr) {
    let (mut sink, mut stream) = socket.split();
    let hub = st.hub.clone();
    let engine = st.engine.clone();
    let cfg = st.cfg.clone();
    let storage = st.storage.clone();
    let client = hub.new_client(addr.to_string());
    hub.add(client.clone());
    // hello
    {
        let profile = engine.profile();
        let snapshot = engine.snapshot().await;
        let hello = json!({
            "type": "hello",
            "server": "sdrscan",
            "version": VERSION,
            "device": engine.device.info(),
            "devices": engine.devices_json().await,
            "profile": profile.to_json(),
            "state": snapshot,
            "recordings_total": storage.count(),
            "record_filter": cfg.record_filter(),
            "record_filter_builtins": cfg.record_filter_builtins(),
            "record_filter_presets": cfg.record_filter_presets(),
        });
        client.send_json(&hello);
    }
    // sender task
    let sender_client = client.clone();
    let sender = tokio::spawn(async move {
        let mut rx = sender_client.subscribe();
        loop {
            while let Some(item) = sender_client.try_pop() {
                let (sent, bytes) = match item {
                    hub::Out::Text(t) => {
                        let len = t.len();
                        (sink.send(Message::Text(t.as_str().to_string().into())).await, len)
                    }
                    hub::Out::Bin(b) => {
                        let len = b.len();
                        (sink.send(Message::Binary(b.as_ref().clone().into())).await, len)
                    }
                };
                match sent {
                    Ok(()) => sysmon::add_tx(bytes),
                    Err(_) => return,
                }
            }
            if sender_client.is_closed() {
                break;
            }
            if rx.changed().await.is_err() {
                break;
            }
        }
        let _ = sink.close().await;
    });

    // receive loop
    while let Some(Ok(msg)) = stream.next().await {
        match msg {
            Message::Text(text) => {
                sysmon::add_rx(text.as_str().len());
                if let Ok(Value::Object(map)) = serde_json::from_str::<Value>(text.as_str()) {
                    handle_ws(&st, &engine, &cfg, &hub, &client, Value::Object(map)).await;
                }
            }
            Message::Binary(bin) => {
                sysmon::add_rx(bin.len());
            }
            Message::Close(_) => break,
            _ => {}
        }
    }
    hub.discard(client.id);
    client.close();
    sender.abort();
}

async fn broadcast_record_filter(hub: &Hub, cfg: &config::Config) {
    hub.publish_json(&json!({
        "type": "record_filter",
        "filter": cfg.record_filter(),
        "builtins": cfg.record_filter_builtins(),
        "presets": cfg.record_filter_presets(),
    }));
}

async fn handle_ws(st: &AppState, engine: &Arc<Engine>, cfg: &Arc<config::Config>, hub: &Arc<Hub>, client: &hub::Client, msg: Value) {
    let Some(obj) = msg.as_object() else { return };
    let kind = obj.get("type").and_then(|v| v.as_str()).unwrap_or("");
    let publish_state = || async { engine.emit_state().await };
    match kind {
        "spectrum_subscribe" => {
            // Per-client pause/resume of live spectrum frames (inactive tab).
            let on = obj
                .get("on")
                .or_else(|| obj.get("enabled"))
                .map(json_bool)
                .unwrap_or(true);
            hub.set_client_spectrum(client.id, on);
        }
        "start" => engine.start(true).await,
        "stop" => engine.stop().await,
        "stop_scan" => {
            engine.stop_scan().await;
            publish_state().await;
        }
        "tune" => {
            let Some(freq) = obj.get("freq").and_then(json_u64) else {
                hub.publish_json(&json!({"type": "error", "message": "bad tune request"}));
                return;
            };
            let mode = obj.get("mode").map(value_to_string).unwrap_or_else(|| "nfm".into());
            engine.tune(freq, mode).await;
        }
        "mode" => {
            if engine.set_mode(obj.get("mode").cloned().unwrap_or(Value::Null)).await {
                publish_state().await;
            }
        }
        "device_config" => {
            let id = obj.get("id").or_else(|| obj.get("device_id")).cloned();
            let id_text = id
                .as_ref()
                .and_then(|v| v.as_str().map(|s| s.to_string()))
                .unwrap_or_default();
            let role = obj.get("role").cloned();
            let rate = obj.get("sample_rate").or_else(|| obj.get("rate")).cloned();
            let mut handled = false;
            if role.as_ref().map(|v| !v.is_null()).unwrap_or(false)
                || rate.as_ref().map(|v| !v.is_null()).unwrap_or(false)
            {
                if engine.set_device_config(id, role, rate).await {
                    handled = true;
                }
            }
            let num = |v: Option<&Value>| -> Option<f64> {
                let v = v?;
                v.as_f64().or_else(|| {
                    v.as_str()
                        .and_then(|s| s.trim().replace(',', ".").parse::<f64>().ok())
                })
            };
            let lna = num(obj.get("lna_gain").or_else(|| obj.get("lna_db")));
            let vga = num(obj.get("vga_gain").or_else(|| obj.get("vga_db")));
            let amp = obj
                .get("amp")
                .or_else(|| obj.get("amp_enabled"))
                .and_then(|v| match v {
                    Value::Bool(b) => Some(*b),
                    Value::Number(n) => n.as_i64().map(|x| x != 0),
                    Value::String(s) => Some(!matches!(
                        s.trim().to_ascii_lowercase().as_str(),
                        "0" | "false" | "no" | "off" | ""
                    )),
                    _ => None,
                });
            if lna.is_some() || vga.is_some() || amp.is_some() {
                let dev_id = if id_text.trim().is_empty() {
                    None
                } else {
                    Some(id_text.as_str())
                };
                if st
                    .engine
                    .device
                    .set_device_gain_profile(dev_id, lna, vga, amp)
                    .await
                {
                    handled = true;
                }
            }
            for option_key in [
                "ppm",
                "bias_tee",
                "offset_tuning",
                "direct_sampling",
                "digital_agc",
                "baseband_filter_hz",
                "antenna",
                "wire_format",
                "num_recv_frames",
                "recv_frame_size",
                "master_clock_rate",
                "clock_source",
                "time_source",
            ] {
                let Some(value) = obj.get(option_key) else { continue };
                let dev_id = if id_text.trim().is_empty() {
                    None
                } else {
                    Some(id_text.as_str())
                };
                if st
                    .engine
                    .device
                    .set_device_option(dev_id, option_key, value)
                    .await
                {
                    handled = true;
                }
            }
            if handled {
                publish_state().await;
            }
        }
        "record" => {
            let on = obj.get("on").map(json_bool).unwrap_or(true);
            engine.set_manual_record(on).await;
        }
        "spectrum_config" => {
            if let Some(fft) = obj.get("fft").filter(|v| !v.is_null()) {
                engine.set_spectrum_bins(fft.clone()).await;
            }
            engine.set_waterfall_config(obj.get("avg").cloned(), obj.get("flatten").cloned()).await;
            if let Some(fps) = obj.get("fps").filter(|v| !v.is_null()) {
                engine.set_spectrum_fps(Some(fps.clone())).await;
            }
            let has_filter = ["window", "filter_window", "order", "filter_order", "audio", "filter_audio"]
                .iter()
                .any(|k| obj.get(*k).map(|v| !v.is_null()).unwrap_or(false));
            if has_filter {
                let window = obj.get("window").or_else(|| obj.get("filter_window")).cloned();
                let order = obj.get("order").or_else(|| obj.get("filter_order")).cloned();
                let audio = obj.get("audio").or_else(|| obj.get("filter_audio")).cloned();
                engine.set_channel_filter(window, order, audio).await;
            }
            publish_state().await;
        }
        "bandwidth" => {
            if engine.set_bandwidth(obj.get("hz").cloned().unwrap_or(Value::Null), obj.get("mode").cloned()).await {
                publish_state().await;
            }
        }
        "multi_overlap" => {
            let v = obj.get("percent").or_else(|| obj.get("overlap_percent")).cloned().unwrap_or(Value::Null);
            if engine.set_multi_overlap(v).await {
                publish_state().await;
            }
        }
        "sample_rate" => {
            if engine.set_sample_rate(obj.get("hz").cloned().unwrap_or(Value::Null)).await {
                publish_state().await;
            }
        }
        "wideband_config" => {
            let channels = obj.get("channels").or_else(|| obj.get("wideband_scan_channels")).cloned();
            let dwell = obj.get("dwell_ms").or_else(|| obj.get("wideband_scan_dwell_ms")).cloned();
            let tile_pct = obj.get("tile_percent").or_else(|| obj.get("wideband_tile_percent")).cloned();
            let nearest = obj.get("nearest_peak").or_else(|| obj.get("wideband_nearest_peak")).cloned();
            if engine.set_wideband_config(channels, dwell, tile_pct, nearest).await {
                publish_state().await;
            }
        }
        "ignore_freq" => {
            let ignored = match obj.get("ignored") {
                Some(Value::String(s)) => !matches!(s.trim().to_lowercase().as_str(), "0" | "false" | "no" | "off"),
                Some(v) => json_bool(v),
                None => true,
            };
            if engine.set_ignored_freq(obj.get("freq").cloned().unwrap_or(Value::Null), ignored).await {
                let profile = engine.profile();
                save_profile(cfg, &profile);
                hub.publish_json(&json!({"type": "profile", "profile": profile.to_json()}));
            } else {
                hub.publish_json(&json!({"type": "error", "message": "invalid ignore_freq request"}));
            }
        }
        "noise_gate" => {
            let value = obj.get("on").map(json_bool).unwrap_or(true);
            let mut patch = Map::new();
            patch.insert("noise_gate".into(), json!(value));
            cfg.save_receiver_settings(&patch);
            publish_state().await;
        }
        "record_filter" => {
            let Some(data) = obj.get("filter").filter(|v| v.is_object()) else {
                hub.publish_json(&json!({"type": "error", "message": "invalid record_filter request"}));
                return;
            };
            if let Err(e) = cfg.save_record_filter(data) {
                hub.publish_json(&json!({"type": "error", "message": format!("cannot save record_filter: {e}")}));
                return;
            }
            broadcast_record_filter(hub, cfg).await;
            publish_state().await;
        }
        "record_filter_preset" => {
            let name = obj.get("name").map(value_to_string).unwrap_or_default().trim().to_string();
            let Some(data) = obj.get("filter").filter(|v| v.is_object()) else {
                hub.publish_json(&json!({"type": "error", "message": "invalid record_filter_preset request"}));
                return;
            };
            if name.is_empty() {
                hub.publish_json(&json!({"type": "error", "message": "invalid record_filter_preset request"}));
                return;
            }
            if let Err(e) = cfg.save_record_filter_preset(&name, data) {
                hub.publish_json(&json!({"type": "error", "message": format!("cannot save preset: {e}")}));
                return;
            }
            broadcast_record_filter(hub, cfg).await;
        }
        "record_filter_preset_delete" => {
            let name = obj.get("name").map(value_to_string).unwrap_or_default();
            cfg.delete_record_filter_preset(&name);
            broadcast_record_filter(hub, cfg).await;
        }
        "offset" => {
            engine.set_offset(obj.get("hz").cloned().unwrap_or(Value::Null)).await;
        }
        "gain" => {
            if engine.set_gain(obj.get("db").cloned().unwrap_or(Value::Null)).await {
                publish_state().await;
            }
        }
        "profile" => {
            let Some(pv) = obj.get("profile") else {
                hub.publish_json(&json!({"type": "error", "message": "invalid profile: missing"}));
                return;
            };
            match models::ScanProfile::from_value(pv) {
                Ok(profile) => {
                    let val = profile.to_json();
                    engine.set_profile(profile).await;
                    save_profile(cfg, &engine.profile());
                    hub.publish_json(&json!({"type": "profile", "profile": val}));
                }
                Err(e) => hub.publish_json(&json!({"type": "error", "message": format!("invalid profile: {e}")})),
            }
        }
        "status" => publish_state().await,
        "uvd_status" => {
            let uvd = engine.snapshot().await.get("uvd").cloned().unwrap_or(Value::Null);
            hub.publish_json(&json!({"type": "uvd", "uvd": uvd}));
        }
        "ping" | "hello" => {}
        other => {
            hub.publish_json(&json!({"type": "warn", "message": format!("unknown message type: {other:?}")}));
        }
    }
    let _ = st;
}

// ---------------------------------------------------------------------------
// background tasks
// ---------------------------------------------------------------------------
async fn purge_loop(storage: Arc<storage::Storage>, cfg: Arc<config::Config>) {
    loop {
        let removed = storage.purge(cfg.retention_hours);
        if removed > 0 {
            eprintln!("[purge] removed {removed} old recordings");
        }
        tokio::time::sleep(Duration::from_secs(cfg.purge_interval_seconds.max(1))).await;
    }
}

async fn state_writer(cfg: Arc<config::Config>, engine: Arc<Engine>, hub: Arc<Hub>) {
    loop {
        let payload = (|| async {
            let snap = engine.snapshot().await;
            let Some(obj) = snap.as_object() else { return };
            let mut payload = obj.clone();
            payload.insert("profile_data".into(), engine.profile().to_json());
            payload.insert("clients".into(), Value::Array(hub.clients_json()));
            payload.insert("updated_at".into(), json!(Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Micros, true)));
            let text = Value::Object(payload).to_string();
            if let Some(parent) = cfg.state_path.parent() {
                let _ = std::fs::create_dir_all(parent);
            }
            let tmp = cfg.state_path.with_extension("tmp");
            for attempt in 0..5 {
                if std::fs::write(&tmp, &text).is_ok() && std::fs::rename(&tmp, &cfg.state_path).is_ok() {
                    break;
                }
                if attempt == 4 {
                    eprintln!("[state] state file is busy; skipping this update");
                } else {
                    tokio::time::sleep(Duration::from_millis(50)).await;
                }
            }
        })()
        .await;
        let _ = payload;
        tokio::time::sleep(Duration::from_secs(1)).await;
    }
}

// ---------------------------------------------------------------------------
// main
// ---------------------------------------------------------------------------
#[tokio::main]
async fn main() {
    let cfg = config::Config::init();
    let _ = std::fs::create_dir_all(&cfg.data_dir);
    let _ = std::fs::create_dir_all(&cfg.audio_dir);
    let _ = std::fs::create_dir_all(cfg.iq_recordings_dir());

    let storage = match storage::Storage::open(&cfg.db_path, &cfg.audio_dir) {
        Ok(s) => Arc::new(s),
        Err(e) => {
            eprintln!("[storage] cannot open {}: {e}", cfg.db_path.display());
            std::process::exit(1);
        }
    };
    let hub = Arc::new(Hub::new());
    #[cfg(windows)]
    {
        // A B200 kept running across a core restart (even a clean one) often
        // refuses to stream until it is physically replugged.  Reset the FX3
        // through the UHD DLL before discovery so it reboots and UHD reloads
        // firmware + FPGA, exactly like a real replug.
        tuners::rtltcp::reset_windows_b200_ports_for_startup().await;
    }
    let (device, driver, discovery) = tuners::create_device(None).await;
    let engine = Engine::new(device.clone(), storage.clone(), hub.clone());
    {
        let profile = load_profile(&cfg);
        engine.set_profile(profile).await;
    }
    engine.restore_last_tune().await;
    engine.start(false).await;

    tokio::spawn(purge_loop(storage.clone(), cfg.clone()));
    tokio::spawn(state_writer(cfg.clone(), engine.clone(), hub.clone()));

    eprintln!(
        "SDR Scan {} | backend={} | device={} | config={}",
        VERSION,
        device.info().driver,
        device.info().name,
        cfg.config_path.display()
    );
    let dev_info = device.info();
    eprintln!(
        "devices: {} [{}]",
        dev_info.name, dev_info.driver
    );
    eprintln!("server on {}:{}", cfg.host, cfg.port);
    if let Some(lan) = config::lan_address() {
        eprintln!("LAN address: {lan}:{}", cfg.port);
    }

    let updater = Arc::new(updater::Updater::new(&cfg, VERSION));
    let (shutdown_tx, mut shutdown_rx) = tokio::sync::watch::channel(false);
    let st = AppState {
        cfg: cfg.clone(),
        storage,
        hub,
        engine: engine.clone(),
        updater,
        started_at: Instant::now(),
        device_driver: Arc::new(driver),
        shutdown: shutdown_tx,
    };

    let app = Router::new()
        .route("/api/health", get(health))
        .route("/api/system", get(system_stats))
        .route("/api/system/shutdown", post(shutdown_core))
        .route("/api/update/check", get(update_check))
        .route("/api/update/status", get(update_status))
        .route("/api/update/start", post(update_start))
        .route("/api/status", get(status))
        .route("/api/uvd", get(uvd_status))
        .route("/api/sdrs", get(sdrs))
        .route("/api/mock/config", get(mock_config_get).post(mock_config_post))
        .route("/api/mock/reshuffle", post(mock_reshuffle))
        .route("/api/clients", get(clients))
        .route("/api/profile", get(get_profile).post(set_profile))
        .route("/api/recordings", get(list_recordings))
        .route("/api/recordings/{id}", get(get_recording).delete(delete_recording))
        .route("/api/recordings/{id}/audio", get(recording_audio))
        .route("/api/iq/record/start", post(iq_record_start))
        .route("/api/iq/record/devices", get(iq_record_devices))
        .route("/api/iq/record/stop", post(iq_record_stop))
        .route("/api/iq/record/status", get(iq_record_status))
        .route("/api/iq/recordings", get(iq_recordings))
        .route("/api/iq/recordings_dir", get(iq_recordings_dir_get).post(iq_recordings_dir_set))
        .route("/api/iq/recordings/upload", post(iq_recording_upload))
        .route("/api/iq/recordings/{id}", delete(iq_recording_delete))
        .route("/api/iq/recordings/{id}/file", get(iq_recording_file))
        .route("/api/iq/recordings/{id}/open", post(iq_recording_open))
        .route("/api/iq/open", post(iq_open))
        .route("/api/iq/{id}", get(iq_info).delete(iq_close))
        .route("/api/iq/{id}/spectrum", get(iq_spectrum))
        .route("/api/iq/{id}/waterfall", get(iq_waterfall))
        .route("/api/iq/{id}/audio", get(iq_audio))
        .route("/api/iq/{id}/scan", get(iq_scan))
        .route("/ws", get(ws_handler))
        .route("/sw.js", get(sw_cleanup))
        .route("/", get(root_removed))
        .route("/index.html", get(root_removed))
        .with_state(st);

    let addr = format!("{}:{}", cfg.host, cfg.port);
    let listener = match tokio::net::TcpListener::bind(&addr).await {
        Ok(l) => l,
        Err(e) => {
            eprintln!("[server] cannot bind {addr}: {e}");
            std::process::exit(1);
        }
    };
    let serve = axum::serve(listener, app.into_make_service_with_connect_info::<SocketAddr>());
    tokio::select! {
        res = serve => {
            if let Err(e) = res {
                eprintln!("[server] error: {e}");
            }
        }
        _ = async {
            while !*shutdown_rx.borrow() {
                if shutdown_rx.changed().await.is_err() {
                    std::future::pending::<()>().await;
                }
            }
            // Give the local HTTP shutdown response time to reach the agent.
            tokio::time::sleep(Duration::from_millis(150)).await;
        } => {
            eprintln!("[server] graceful shutdown");
        }
        _ = tokio::signal::ctrl_c() => {
            eprintln!("[server] shutdown signal");
        }
    }
    if let Some(handle) = discovery {
        handle.close().await;
    }
    engine.stop().await;
    // Explicitly close the device tree so UHD sessions are stopped/deleted
    // before process exit.
    if let Err(e) = device.close().await {
        eprintln!("[server] device close error: {e}");
    }
}

// Keep imports referenced
#[allow(dead_code)]
fn _keep(_: Option<()>) {
    let _ = json_f64(&Value::Null);
    let _ = base64::engine::general_purpose::STANDARD;
    let _ = Ordering::Relaxed;
    let _ = PathBuf::new();
    let _ = Engine::devices_json;
}
