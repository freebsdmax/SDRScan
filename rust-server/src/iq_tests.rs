// SPDX-License-Identifier: GPL-3.0-or-later
//! Tests for the IQ layer (included from iq.rs via #[path]).
use super::*;
use std::process::Command;
use std::sync::atomic::{AtomicU64, Ordering};

static TEST_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());
static TMP_COUNTER: AtomicU64 = AtomicU64::new(0);

fn lock() -> std::sync::MutexGuard<'static, ()> {
    TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner())
}

fn temp_dir(tag: &str) -> PathBuf {
    let n = TMP_COUNTER.fetch_add(1, Ordering::Relaxed);
    let dir = std::env::temp_dir().join(format!(
        "sdrscan-rust-iq-{}-{}-{}",
        std::process::id(),
        tag,
        n
    ));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn write_tone_cu8(path: &Path, sr: u32, seconds: f64, tones: &[(f64, f64)], noise_amp: f64) {
    let n = (sr as f64 * seconds).round() as usize;
    let mut bytes = Vec::with_capacity(n * 2);
    let mut state: u64 = 0x1234_5678_9abc_def0;
    let mut next = || -> f64 {
        state = state
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        let v = (state >> 11) as f64 / (1u64 << 53) as f64;
        v * 2.0 - 1.0
    };
    for i in 0..n {
        let t = i as f64 / sr as f64;
        let mut re = 0.0;
        let mut im = 0.0;
        for (f, a) in tones {
            let ph = 2.0 * std::f64::consts::PI * f * t;
            re += a * ph.cos();
            im += a * ph.sin();
        }
        re += next() * noise_amp;
        im += next() * noise_amp;
        let u = |v: f64| -> u8 {
            ((v.clamp(-1.0, 1.0) * 127.5 + 127.5).round() as i32).clamp(0, 255) as u8
        };
        bytes.push(u(re));
        bytes.push(u(im));
    }
    std::fs::write(path, bytes).unwrap();
}

fn decode_b64(v: &Value) -> Vec<u8> {
    base64::engine::general_purpose::STANDARD
        .decode(v["data"].as_str().unwrap())
        .unwrap()
}

fn hex_to_bytes(s: &str) -> Vec<u8> {
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap())
        .collect()
}

fn pcm_i16(bytes: &[u8]) -> Vec<i16> {
    bytes
        .chunks_exact(2)
        .map(|c| i16::from_le_bytes([c[0], c[1]]))
        .collect()
}

#[test]
fn safe_name_rules() {
    assert_eq!(safe_name(""), "capture.iq");
    assert_eq!(safe_name("foo/bar/"), "bar");
    assert_eq!(safe_name("../evil name.iq"), "evil_name.iq");
    assert_eq!(safe_name("file (1).cu8"), "file_1_.cu8");
    assert_eq!(safe_name("///"), "capture.iq");
    assert_eq!(safe_name("..."), "capture.iq");
    assert_eq!(safe_name("C:foo"), "foo");
    assert_eq!(safe_name("C:\\dir\\file (1).cu8"), "file_1_.cu8");
    assert_eq!(safe_name(".hidden.iq"), "hidden.iq");
    assert_eq!(safe_name(&"a".repeat(100)), "a".repeat(80));
}

#[test]
fn recorder_writes_cu8_and_metadata() {
    let _g = lock();
    reset_sessions_for_tests();
    let dir = temp_dir("recorder");
    let meta = {
        let opts = IqRecorderOptions {
            mode: "nfm",
            offset_hz: 1200.0,
            bandwidth_hz: 12500.0,
            fft: 2048,
            avg: 8,
            flatten: false,
            directory: None,
            device_id: None,
            device_name: None,
        };
        let mut rec = IqRecorder::new(&dir, 240_000.0, 145_500_000.0, opts).unwrap();
        assert!(rec.rec_id.ends_with("_145.3800-145.6200MHz"));
        assert_eq!(rec.path.extension().unwrap(), "cu8");
        let data: Vec<u8> = (0..1101).map(|i| (i % 251) as u8).collect();
        rec.write(&data); // 1100 usable bytes (odd trailing byte dropped)
        assert_eq!(rec.bytes_written, 1100);
        assert_eq!(rec.samples, 550);
        assert!((rec.duration_s() - 550.0 / 240_000.0).abs() < 1e-12);
        rec.write(&[]);
        rec.write(&[7u8]); // < 2 bytes -> ignored
        assert_eq!(rec.bytes_written, 1100);
        let meta = rec.stop().expect("metadata");
        assert!(rec.stop().is_none());
        assert!(rec.is_closed());
        rec.write(&[1, 2, 3, 4]); // ignored after stop
        meta
    };
    // file contents
    let base = dir.join("iq_recordings");
    let name = meta["name"].as_str().unwrap();
    let file = base.join(name);
    assert_eq!(std::fs::metadata(&file).unwrap().len(), 1100);
    assert_eq!(meta["id"], json!(name.trim_end_matches(".cu8")));
    assert_eq!(meta["file"], json!(name));
    assert_eq!(meta["format"], json!("cu8"));
    assert_eq!(meta["sample_rate"], json!(240_000.0));
    assert_eq!(meta["center_freq"], json!(145_500_000.0));
    assert_eq!(meta["mode"], json!("nfm"));
    assert_eq!(meta["offset_hz"], json!(1200.0));
    assert_eq!(meta["bandwidth_hz"], json!(12500.0));
    assert_eq!(meta["fft"], json!(2048));
    assert_eq!(meta["avg"], json!(8));
    assert_eq!(meta["flatten"], json!(false));
    assert_eq!(meta["samples"], json!(550));
    assert_eq!(meta["size_bytes"], json!(1100));
    assert!((meta["duration_s"].as_f64().unwrap() - 550.0 / 240_000.0).abs() < 1e-12);
    let created = meta["created_at"].as_str().unwrap();
    assert!(created.ends_with("+00:00"), "created_at={created}");
    // sidecar
    let sidecar = base.join(format!("{}.json", meta["id"].as_str().unwrap()));
    assert!(sidecar.is_file());
    let side_val: Value =
        serde_json::from_str(&std::fs::read_to_string(&sidecar).unwrap()).unwrap();
    assert_eq!(side_val, meta);
    assert!(!base
        .join(format!("{}.json.tmp", meta["id"].as_str().unwrap()))
        .exists());

    // list_recordings recomputes from the actual file
    let list = list_recordings(&dir, None);
    assert_eq!(list.len(), 1);
    let item = &list[0];
    assert_eq!(item["id"], meta["id"]);
    assert_eq!(item["name"], meta["name"]);
    assert_eq!(item["format"], json!("cu8"));
    assert_eq!(item["samples"], json!(550));
    assert_eq!(item["size_bytes"], json!(1100));
    assert_eq!(item["mode"], json!("nfm"));

    // open as persistent analysis session
    let rid = meta["id"].as_str().unwrap();
    let sess = open_recording(&dir, rid, None).unwrap();
    assert!(sess.persistent);
    assert_eq!(sess.format, "cu8");
    assert_eq!(sess.kind, "u8");
    assert_eq!(sess.sample_rate, 240_000.0);
    assert_eq!(sess.center_freq, 145_500_000.0);
    assert_eq!(sess.total_samples, 550);
    assert_eq!(sess.bytes_per_iq, 2);
    assert_eq!(
        sess.path.file_name().unwrap().to_string_lossy().to_string(),
        name.to_string()
    );
    let sj = sess.to_json();
    assert_eq!(sj["iq_id"], json!(sess.id));
    assert_eq!(sj["name"], json!(name));
    assert_eq!(sj["format"], json!("cu8"));
    assert_eq!(sj["sample_rate"], json!(240_000.0));
    assert_eq!(sj["center_freq"], json!(145_500_000.0));
    assert_eq!(sj["samples"], json!(550));
    assert_eq!(sj["size_bytes"], json!(1100));
    assert_eq!(
        sj["modes"],
        json!(["am", "nfm", "wfm", "usb", "lsb", "p25", "dmr", "nxdn", "nxdn96"])
    );
    assert_eq!(sj["mode"], json!("nfm"));
    assert_eq!(sj["offset_hz"], json!(1200.0));
    assert_eq!(sj["bandwidth_hz"], json!(12500.0));
    assert_eq!(sj["fft"], json!(2048));
    assert_eq!(sj["avg"], json!(8));
    assert_eq!(sj["flatten"], json!(false));
    assert!(get_session(&sess.id).is_some());
    // session for a recording kept in the sessions listing
    assert_eq!(list_recordings(&dir, None).len(), 1);
    // closing a persistent session keeps the recording on disk
    assert!(close_session(&sess.id));
    assert!(!close_session(&sess.id));
    assert!(file.exists() && sidecar.exists());

    // unknown / invalid ids
    assert_eq!(
        open_recording(&dir, "missing", None).unwrap_err().status_code(),
        404
    );
    assert_eq!(
        open_recording(&dir, "../evil", None).unwrap_err().status_code(),
        400
    );
    assert_eq!(
        delete_recording(&dir, "bad/id", None).unwrap_err().status_code(),
        400
    );
    assert!(!delete_recording(&dir, "missing", None).unwrap());
    // delete removes both data and metadata
    assert!(delete_recording(&dir, rid, None).unwrap());
    assert!(!file.exists());
    assert!(!sidecar.exists());
    assert!(!delete_recording(&dir, rid, None).unwrap());
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn recorder_discards_tiny_or_failed_recordings() {
    let _g = lock();
    let dir = temp_dir("tiny");
    let mut rec = IqRecorder::new(&dir, 48_000.0, 0.0, IqRecorderOptions::default()).unwrap();
    assert!(rec
        .path
        .file_name()
        .unwrap()
        .to_string_lossy()
        .contains("_0MHz"));
    // avg clamped to 1..16, fft 0 -> 1024, mode/labels
    let opts = IqRecorderOptions {
        avg: 100,
        fft: 0,
        mode: "",
        ..Default::default()
    };
    let mut rec2 = IqRecorder::new(&dir, 48_000.0, 0.0, opts).unwrap();
    assert_eq!(rec2.avg, 16);
    assert_eq!(rec2.fft, 1024);
    rec2.write(&[1, 2, 3, 4, 5, 6, 7, 8]);
    assert!(rec2.stop().is_none());
    rec.write(&[0u8; 30]);
    assert!(rec.stop().is_none()); // < 32 bytes -> discarded
    assert!(!rec.path.exists());
    assert_eq!(list_recordings(&dir, None).len(), 0);
    // bad sample rate
    let err = IqRecorder::new(&dir, 0.0, 0.0, IqRecorderOptions::default())
        .err()
        .unwrap();
    assert_eq!(err.detail(), "некоректна частота дискретизації для запису IQ");
    // exactly 32 bytes is kept
    let mut rec3 = IqRecorder::new(&dir, 48_000.0, 0.0, IqRecorderOptions::default()).unwrap();
    rec3.write(&[0u8; 32]);
    let meta = rec3.stop().unwrap();
    assert_eq!(meta["size_bytes"], json!(32));
    assert_eq!(meta["samples"], json!(16));
    // filename + metadata carry the captured frequency range, not just center
    let mut rec4 =
        IqRecorder::new(&dir, 40_000_000.0, 100_000_000.0, IqRecorderOptions::default()).unwrap();
    assert!(rec4
        .path
        .file_name()
        .unwrap()
        .to_string_lossy()
        .contains("80.0000-120.0000MHz"));
    rec4.write(&[0u8; 32]);
    let meta4 = rec4.stop().unwrap();
    assert_eq!(meta4["freq_low_hz"], json!(80_000_000.0));
    assert_eq!(meta4["freq_high_hz"], json!(120_000_000.0));
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn list_recordings_sorting_and_skips_bad_entries() {
    let _g = lock();
    let base = temp_dir("list");
    let custom = temp_dir("list_custom");
    // default dir: base/iq_recordings ; custom dir used when provided
    assert_eq!(recordings_dir(&base, None), base.join("iq_recordings"));
    assert_eq!(
        recordings_dir(&base, Some(Path::new("  "))),
        base.join("iq_recordings")
    );
    let rcustom = recordings_dir(&base, Some(&custom));
    assert_eq!(rcustom, resolve_path(&custom));

    let write_entry = |folder: &Path, id: &str, file_name: &str, created: &str, rate: f64| {
        std::fs::create_dir_all(folder).unwrap();
        if !file_name.is_empty() {
            std::fs::write(folder.join(file_name), vec![0u8; 200]).unwrap();
        }
        let meta = json!({
            "id": id, "name": format!("name-{id}"), "file": file_name,
            "sample_rate": rate, "center_freq": 100.0, "created_at": created, "extra": 5
        });
        std::fs::write(
            folder.join(format!("{id}.json")),
            serde_json::to_string(&meta).unwrap(),
        )
        .unwrap();
    };
    let folder = base.join("iq_recordings");
    write_entry(&folder, "a", "a.cu8", "2026-01-01T00:00:00+00:00", 240_000.0);
    write_entry(&folder, "b", "b.cu8", "2026-03-01T00:00:00+00:00", 0.0);
    write_entry(&folder, "c", "c.cu8", "2026-02-01T00:00:00+00:00", 48_000.0);
    // metadata whose data file does not exist is skipped
    std::fs::write(
        folder.join("nofile.json"),
        serde_json::to_string(&json!({"id": "nofile", "file": "missing.cu8", "sample_rate": 48000})).unwrap(),
    )
    .unwrap();
    std::fs::write(folder.join("broken.json"), "{not json").unwrap();
    std::fs::write(folder.join("array.json"), "[1,2,3]").unwrap();
    // metadata without id/created_at falls back to file stem / id
    std::fs::write(
        folder.join("stemid.json"),
        serde_json::to_string(&json!({"file": "a.cu8"})).unwrap(),
    )
    .unwrap();

    let list = list_recordings(&base, None);
    let ids: Vec<&str> = list.iter().map(|m| m["id"].as_str().unwrap()).collect();
    assert_eq!(ids, vec!["stemid", "b", "c", "a"]);
    let b = list.iter().find(|m| m["id"] == "b").unwrap();
    assert_eq!(b["samples"], json!(100));
    assert_eq!(b["size_bytes"], json!(200));
    assert_eq!(b["duration_s"], json!(0.0));
    let a = list.iter().find(|m| m["id"] == "a").unwrap();
    assert_eq!(a["duration_s"].as_f64().unwrap(), 100.0 / 240_000.0);
    assert_eq!(a["extra"], json!(5));
    assert_eq!(a["name"], json!("name-a"));
    let stem = list.iter().find(|m| m["id"] == "stemid").unwrap();
    assert_eq!(stem["name"], json!("a.cu8")); // fallback to file name
    assert_eq!(stem["format"], json!("cu8"));
    // custom directory
    write_entry(&custom, "z", "z.cu8", "2026-04-01T00:00:00+00:00", 240_000.0);
    let clist = list_recordings(&base, Some(&custom));
    assert_eq!(clist.len(), 1);
    assert_eq!(clist[0]["id"], json!("z"));

    // open_recording rejects path traversal / corrupt metadata / bad params
    let outside = base.join("outside.cu8");
    std::fs::write(&outside, vec![1u8; 64]).unwrap();
    std::fs::write(
        folder.join("evil.json"),
        serde_json::to_string(&json!({"id":"evil","file":"../outside.cu8","sample_rate":48000}))
            .unwrap(),
    )
    .unwrap();
    let err = open_recording(&base, "evil", None).unwrap_err();
    assert_eq!(err.status_code(), 404);
    assert_eq!(err.detail(), "файл IQ-запису відсутній");
    std::fs::write(folder.join("corrupt.json"), "{bad").unwrap();
    let err = open_recording(&base, "corrupt", None).unwrap_err();
    assert_eq!(err.detail(), "пошкоджені метадані IQ-запису");
    let err = open_recording(&base, "missing", None).unwrap_err();
    assert_eq!(err.detail(), "IQ-запис не знайдено");
    std::fs::write(
        folder.join("lowrate.json"),
        serde_json::to_string(&json!({"id":"lowrate","file":"a.cu8","sample_rate":1000}))
            .unwrap(),
    )
    .unwrap();
    assert_eq!(
        open_recording(&base, "lowrate", None).unwrap_err().detail(),
        "некоректна частота дискретизації IQ-запису"
    );
    std::fs::write(
        folder.join("short.json"),
        serde_json::to_string(&json!({"id":"short","file":"tiny.cu8","sample_rate":48000}))
            .unwrap(),
    )
    .unwrap();
    std::fs::write(folder.join("tiny.cu8"), vec![0u8; 20]).unwrap();
    assert_eq!(
        open_recording(&base, "short", None).unwrap_err().detail(),
        "IQ-запис порожній"
    );
    let _ = std::fs::remove_dir_all(&base);
    let _ = std::fs::remove_dir_all(&custom);
}

fn make_wav_f32(path: &Path, rate: u32, samples: &[(f32, f32)]) {
    let data_len = (samples.len() * 8) as u32;
    let mut v = Vec::new();
    v.extend_from_slice(b"RIFF");
    v.extend_from_slice(&(36u32 + data_len + 12).to_le_bytes());
    v.extend_from_slice(b"WAVE");
    v.extend_from_slice(b"JUNK");
    v.extend_from_slice(&4u32.to_le_bytes());
    v.extend_from_slice(&[0u8; 4]);
    v.extend_from_slice(b"fmt ");
    v.extend_from_slice(&16u32.to_le_bytes());
    v.extend_from_slice(&3u16.to_le_bytes());
    v.extend_from_slice(&2u16.to_le_bytes());
    v.extend_from_slice(&rate.to_le_bytes());
    v.extend_from_slice(&(rate * 8).to_le_bytes());
    v.extend_from_slice(&8u16.to_le_bytes());
    v.extend_from_slice(&32u16.to_le_bytes());
    v.extend_from_slice(b"data");
    v.extend_from_slice(&data_len.to_le_bytes());
    for (i, q) in samples {
        v.extend_from_slice(&i.to_le_bytes());
        v.extend_from_slice(&q.to_le_bytes());
    }
    std::fs::write(path, v).unwrap();
}

#[test]
fn register_upload_formats_and_readers() {
    let _g = lock();
    reset_sessions_for_tests();
    let dir = temp_dir("upload");
    let iqdir = _iq_dir(&dir);
    // cu8: 16 samples, first two known
    let mut cu8 = vec![0u8, 255, 127, 128];
    cu8.extend(vec![127u8; 28]);
    let p_cu8 = iqdir.join("tok_capture.cu8");
    std::fs::write(&p_cu8, &cu8).unwrap();
    let (token, path) = new_upload_path(&dir, "capture.cu8");
    assert!(token.len() == 16
        && token
            .chars()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase()));
    assert_eq!(path.parent().unwrap(), iqdir.as_path());
    assert_eq!(
        path.file_name().unwrap().to_string_lossy(),
        format!("{token}_capture.cu8")
    );
    let sess = register_upload(&token, &p_cu8, "capture.cu8", "auto", 240_000, 145_500_000.0).unwrap();
    assert_eq!(sess.format, "cu8");
    assert_eq!(sess.kind, "u8");
    assert_eq!(sess.total_samples, 16);
    assert_eq!(sess.sample_rate, 240_000.0);
    assert_eq!(sess.center_freq, 145_500_000.0);
    assert_eq!(sess.to_json()["name"], json!("capture.cu8"));
    assert!(!sess.persistent);
    let iq = read_iq(&sess, 0, 4);
    assert_eq!(iq.len(), 4);
    assert!((iq[0].re + 1.0).abs() < 1e-6 && (iq[0].im - 1.0).abs() < 1e-6);
    assert!((iq[1].re - (127.0 - 127.5) as f32 / 127.5).abs() < 1e-6);
    assert!((iq[1].im - (128.0 - 127.5) as f32 / 127.5).abs() < 1e-6);
    // clamping
    assert_eq!(read_iq(&sess, -10, 5).len(), 5);
    assert_eq!(read_iq(&sess, 0, 0).len(), 0);
    assert_eq!(read_iq(&sess, 100, 5).len(), 0);
    assert_eq!(read_iq(&sess, 14, 100).len(), 2);
    // close_session removes non-persistent upload file
    assert!(close_session(&token));
    assert!(!p_cu8.exists());

    // cs16: known samples
    let mut cs16 = Vec::new();
    for (i, q) in [(-32768i16, 32767i16), (16384, -16384)].iter() {
        cs16.extend_from_slice(&i.to_le_bytes());
        cs16.extend_from_slice(&q.to_le_bytes());
    }
    for _ in 2..16 {
        cs16.extend_from_slice(&0i16.to_le_bytes());
        cs16.extend_from_slice(&0i16.to_le_bytes());
    }
    let p_cs16 = iqdir.join("x.cs16");
    std::fs::write(&p_cs16, &cs16).unwrap();
    let s16 = register_upload("cs16tok", &p_cs16, "x.cs16", "auto", 48_000, 0.0).unwrap();
    assert_eq!(s16.format, "cs16");
    assert_eq!(s16.kind, "s16");
    assert_eq!(s16.sample_rate, 48_000.0);
    assert_eq!(s16.bytes_per_iq, 4);
    assert_eq!(s16.center_freq, 0.0);
    let iq = read_iq(&s16, 0, 2);
    assert!((iq[0].re + 1.0).abs() < 1e-7 && (iq[0].im - 32767.0 / 32768.0).abs() < 1e-6);
    assert!((iq[1].re - 0.5).abs() < 1e-7 && (iq[1].im + 0.5).abs() < 1e-7);
    assert!(close_session("cs16tok"));

    // cf32: nan/inf sanitized to 0
    let mut cf32 = Vec::new();
    for (i, q) in [
        (0.5f32, -0.25f32),
        (f32::NAN, f32::INFINITY),
        (f32::NEG_INFINITY, 0.75),
    ]
    .iter()
    {
        cf32.extend_from_slice(&i.to_le_bytes());
        cf32.extend_from_slice(&q.to_le_bytes());
    }
    for _ in 3..16 {
        cf32.extend_from_slice(&0.0f32.to_le_bytes());
        cf32.extend_from_slice(&0.0f32.to_le_bytes());
    }
    let p_cf32 = iqdir.join("x.cf32");
    std::fs::write(&p_cf32, &cf32).unwrap();
    let f32s = register_upload("cf32tok", &p_cf32, "x.cf32", "auto", 1_000_000, -5.0).unwrap();
    assert_eq!(f32s.format, "cf32");
    assert_eq!(f32s.kind, "f32");
    assert_eq!(f32s.center_freq, 0.0); // invalid -> 0
    let iq = read_iq(&f32s, 0, 3);
    assert_eq!((iq[0].re, iq[0].im), (0.5, -0.25));
    assert_eq!((iq[1].re, iq[1].im), (0.0, 0.0));
    assert_eq!((iq[2].re, iq[2].im), (0.0, 0.75));
    assert!(close_session("cf32tok"));

    // explicit format overrides extension; uppercase & whitespace
    let p_weird = iqdir.join("weird.dat");
    std::fs::write(&p_weird, &cu8).unwrap();
    let w = register_upload("weirdtok", &p_weird, "Weird Name", " CU8 ", 96_000, 10.0).unwrap();
    assert_eq!(w.format, "cu8");
    assert_eq!(w.name, "Weird_Name");
    assert!(close_session("weirdtok"));

    // stereo PCM16 WAV
    let wav16_path = iqdir.join("pcm16.wav");
    let mut wav16 = crate::recorder::wav_header(48_000, 2, 16, 32 * 4).to_vec();
    for k in 0..16 {
        let i: i16 = if k == 0 { 16384 } else { 0 };
        let q: i16 = if k == 0 { -16384 } else { 0 };
        wav16.extend_from_slice(&i.to_le_bytes());
        wav16.extend_from_slice(&q.to_le_bytes());
    }
    std::fs::write(&wav16_path, &wav16).unwrap();
    let ws = register_upload("wav16tok", &wav16_path, "pcm16.wav", "auto", 123456, 7.0).unwrap();
    assert_eq!(ws.format, "wav_iq");
    assert_eq!(ws.kind, "s16");
    assert_eq!(ws.sample_rate, 48_000.0);
    assert_eq!(ws.data_offset, 44);
    assert_eq!(ws.total_samples, 16);
    assert_eq!(ws.center_freq, 7.0);
    let iq = read_iq(&ws, 0, 1);
    assert_eq!((iq[0].re, iq[0].im), (0.5, -0.5));
    assert!(close_session("wav16tok"));

    // float32 stereo WAV with a JUNK chunk before fmt
    let wavf_path = iqdir.join("float.wav");
    let mut samples = vec![(0.5f32, -0.5f32)];
    samples.extend((1..16).map(|_| (0.0f32, 0.0f32)));
    make_wav_f32(&wavf_path, 96_000, &samples);
    let wf = register_upload("wavftok", &wavf_path, "float.wav", "wav", 240_000, 0.0).unwrap();
    assert_eq!(wf.format, "wav_iq");
    assert_eq!(wf.kind, "f32");
    assert_eq!(wf.sample_rate, 96_000.0);
    assert_eq!(wf.data_offset, 56);
    assert_eq!(wf.total_samples, 16);
    let iq = read_iq(&wf, 0, 1);
    assert_eq!((iq[0].re, iq[0].im), (0.5, -0.5));
    assert!(close_session("wavftok"));

    // error cases (recreate the source file removed by close_session above)
    std::fs::write(&p_cu8, &cu8).unwrap();
    let empty = iqdir.join("empty.cu8");
    std::fs::write(&empty, []).unwrap();
    assert_eq!(
        register_upload("e1", &empty, "empty.cu8", "cu8", 240_000, 0.0)
            .unwrap_err()
            .detail(),
        "порожній IQ-файл"
    );
    let small = iqdir.join("small.cu8");
    std::fs::write(&small, vec![0u8; 30]).unwrap(); // 15 samples < 16
    assert_eq!(
        register_upload("e2", &small, "small.cu8", "cu8", 240_000, 0.0)
            .unwrap_err()
            .detail(),
        "замало IQ-семплів для аналізу"
    );
    assert_eq!(
        register_upload("e3", &p_cu8, "x", "bogus", 240_000, 0.0)
            .unwrap_err()
            .detail(),
        "невідомий формат IQ: bogus"
    );
    assert_eq!(
        register_upload("e4", &p_cu8, "x", "cu8", 7999, 0.0)
            .unwrap_err()
            .detail(),
        "частота дискретизації має бути 8 кГц…100 МГц"
    );
    assert_eq!(
        register_upload("e5", &p_cu8, "x", "cu8", 100_000_001, 0.0)
            .unwrap_err()
            .detail(),
        "частота дискретизації має бути 8 кГц…100 МГц"
    );
    // invalid center sanitized
    let p_a = iqdir.join("center_a.cu8");
    let p_b = iqdir.join("center_b.cu8");
    std::fs::write(&p_a, &cu8).unwrap();
    std::fs::write(&p_b, &cu8).unwrap();
    let okc = register_upload("e6", &p_a, "x", "cu8", 240_000, f64::NAN).unwrap();
    assert_eq!(okc.center_freq, 0.0);
    assert!(close_session("e6"));
    let okc = register_upload("e7", &p_b, "x", "cu8", 240_000, 2e11).unwrap();
    assert_eq!(okc.center_freq, 0.0);
    assert!(close_session("e7"));
    // WAV errors
    let notwav = iqdir.join("not.wav");
    std::fs::write(&notwav, b"hello world this is not a wav file at all").unwrap();
    assert_eq!(
        register_upload("w1", &notwav, "not.wav", "wav", 240_000, 0.0)
            .unwrap_err()
            .detail(),
        "це не WAV-файл"
    );
    let nowavdata = iqdir.join("nodata.wav");
    std::fs::write(&nowavdata, b"RIFF\x10\x00\x00\x00WAVE").unwrap();
    assert_eq!(
        register_upload("w2", &nowavdata, "nodata.wav", "wav", 240_000, 0.0)
            .unwrap_err()
            .detail(),
        "у WAV немає секцій fmt/data"
    );
    let mono = iqdir.join("mono.wav");
    std::fs::write(&mono, crate::recorder::wav_header(48_000, 1, 16, 64)).unwrap();
    assert_eq!(
        register_upload("w3", &mono, "mono.wav", "wav", 240_000, 0.0)
            .unwrap_err()
            .detail(),
        "для IQ потрібен стерео WAV (2 канали I/Q)"
    );
    let lowrate = iqdir.join("lowrate.wav");
    let mut lr = crate::recorder::wav_header(4000, 2, 16, 64).to_vec();
    lr.extend_from_slice(&[0u8; 64]);
    std::fs::write(&lowrate, &lr).unwrap();
    assert_eq!(
        register_upload("w4", &lowrate, "lowrate.wav", "wav", 240_000, 0.0)
            .unwrap_err()
            .detail(),
        "некоректна частота дискретизації WAV: 4000"
    );
    let pcm24 = iqdir.join("pcm24.wav");
    let mut p24 = crate::recorder::wav_header(48_000, 2, 24, 96).to_vec();
    p24.extend_from_slice(&[0u8; 96]);
    std::fs::write(&pcm24, &p24).unwrap();
    assert_eq!(
        register_upload("w5", &pcm24, "pcm24.wav", "wav", 240_000, 0.0)
            .unwrap_err()
            .detail(),
        "WAV IQ підтримує PCM16 або float32 stereo"
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn session_eviction_keeps_at_most_max_sessions() {
    let _g = lock();
    reset_sessions_for_tests();
    let dir = temp_dir("evict");
    let iqdir = _iq_dir(&dir);
    let p = iqdir.join("src.cu8");
    std::fs::write(&p, vec![0u8; 64]).unwrap();
    let mut paths = Vec::new();
    for i in 0..(MAX_SESSIONS + 2) {
        let dest = iqdir.join(format!("u{i}.cu8"));
        std::fs::copy(&p, &dest).unwrap();
        paths.push(dest.clone());
        register_upload(&format!("s{i}"), &dest, "u.cu8", "cu8", 240_000, 0.0).unwrap();
    }
    assert!(get_session("s0").is_none());
    assert!(get_session("s1").is_none());
    assert!(!paths[0].exists());
    assert!(!paths[1].exists());
    assert!(get_session("s2").is_some());
    assert!(get_session(&format!("s{}", MAX_SESSIONS + 1)).is_some());
    reset_sessions_for_tests();
    for p in &paths[2..] {
        assert!(!p.exists());
    }
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn spectrum_waterfall_demod_scan_synthetic() {
    let _g = lock();
    reset_sessions_for_tests();
    let dir = temp_dir("dsp");
    let iqdir = _iq_dir(&dir);
    let p = iqdir.join("tone.cu8");
    write_tone_cu8(&p, 240_000, 0.2, &[(20_000.0, 0.45), (-35_000.0, 0.15)], 0.03);
    let sess = register_upload("tonetok", &p, "tone.cu8", "cu8", 240_000, 145_500_000.0).unwrap();

    // spectrum frame
    let sp = spectrum_frame(&sess, 0.0, 1024, 4, true).unwrap();
    assert_eq!(sp["fft"], json!(1024));
    assert_eq!(sp["sample_rate"], json!(240_000.0));
    assert_eq!(sp["span_hz"], json!(240_000.0));
    assert_eq!(sp["center_freq"], json!(145_500_000.0));
    assert_eq!(sp["lo"], json!(-10.0));
    assert_eq!(sp["hi"], json!(30.0));
    assert_eq!(sp["time"], json!(0.0));
    let bytes = decode_b64(&sp);
    assert_eq!(bytes.len(), 1024);
    let peak_offset = sp["peak_offset_hz"].as_f64().unwrap();
    // +20 kHz tone should be the strongest peak (bin width ~234 Hz)
    assert!(
        (peak_offset - 20_000.0).abs() < 1000.0,
        "peak_offset={peak_offset}"
    );
    assert!(sp["peak_db"].as_f64().unwrap() > 0.0);
    assert!(sp["noise_db"].as_f64().unwrap().is_finite());
    assert_eq!(bytes.iter().copied().max().unwrap(), 255);
    // flatten=false and avg=1/time near end
    let sp2 = spectrum_frame(&sess, 0.15, 512, 1, false).unwrap();
    assert_eq!(sp2["fft"], json!(512));
    assert_eq!(decode_b64(&sp2).len(), 512);
    assert!(sp2["peak_offset_hz"].as_f64().unwrap().abs() > 0.0);
    // huge time clamps to the last block; tiny fft clamps to 128; huge fft to 8192
    let sp3 = spectrum_frame(&sess, 9999.0, 10, 0, true).unwrap();
    assert_eq!(sp3["fft"], json!(128));
    assert_eq!(decode_b64(&sp3).len(), 128);
    let sp4 = spectrum_frame(&sess, -5.0, 100000, 2, true).unwrap();
    assert_eq!(sp4["fft"], json!(8192));
    assert_eq!(sp4["time"], json!(-5.0));

    // waterfall
    let wf = waterfall_frame(&sess, 24, 256, 8, true).unwrap();
    assert_eq!(wf["rows"], json!(24));
    assert_eq!(wf["fft"], json!(256));
    assert_eq!(wf["sample_rate"], json!(240_000.0));
    assert_eq!(wf["center_freq"], json!(145_500_000.0));
    assert_eq!(wf["noise_db"], json!(0.0));
    let wbytes = decode_b64(&wf);
    assert_eq!(wbytes.len(), 24 * 256);
    assert!(wbytes.iter().any(|&b| b > 0));
    // clamping rows to 16..256 and fft to 256..2048
    let wf2 = waterfall_frame(&sess, 2, 64, 1, false).unwrap();
    assert_eq!(wf2["rows"], json!(16));
    assert_eq!(wf2["fft"], json!(256));
    assert_eq!(decode_b64(&wf2).len(), 16 * 256);
    let wf3 = waterfall_frame(&sess, 999, 8192, 16, true).unwrap();
    assert_eq!(wf3["rows"], json!(256));
    assert_eq!(wf3["fft"], json!(2048));
    assert_eq!(decode_b64(&wf3).len(), 256 * 2048);

    // demod: all modes produce 16 kHz PCM16 of the requested length
    for mode in ["am", "nfm", "wfm", "usb", "lsb"] {
        let pcm = demod_chunk(&sess, 0.0, 0.1, 20_000.0, mode, None).unwrap();
        assert_eq!(pcm.len(), 1600 * 2, "mode {mode}");
        let samples = pcm_i16(&pcm);
        let peak = samples.iter().map(|v| (*v as i32).abs()).max().unwrap();
        assert!(peak > 100, "mode {mode} silent: peak={peak}");
    }
    // usb with the +20k tone moved to DC is strong; lsb at +20k sees mostly noise
    let usb = pcm_i16(&demod_chunk(&sess, 0.0, 0.1, 20_000.0, "usb", None).unwrap());
    let lsb = pcm_i16(&demod_chunk(&sess, 0.0, 0.1, 20_000.0, "lsb", None).unwrap());
    let rms = |v: &[i16]| -> f64 {
        (v.iter().map(|&x| (x as f64).powi(2)).sum::<f64>() / v.len() as f64).sqrt()
    };
    assert!(rms(&usb) > rms(&lsb));
    // mode casing / empty defaults to nfm; bw explicit
    let a = demod_chunk(&sess, 0.0, 0.05, 0.0, "", None).unwrap();
    let b = demod_chunk(&sess, 0.0, 0.05, 0.0, "NFM", Some(12500.0)).unwrap();
    assert_eq!(a, b);
    // duration clamps [0.05, 5.0]
    assert_eq!(demod_chunk(&sess, 0.0, 0.0, 0.0, "nfm", None).unwrap().len(), 800 * 2);
    assert_eq!(
        demod_chunk(&sess, 0.0, 99.0, 0.0, "nfm", None).unwrap().len(),
        5 * 16000 * 2
    );
    // start beyond the file -> silence
    let tail = demod_chunk(&sess, 100.0, 0.05, 0.0, "nfm", None).unwrap();
    assert_eq!(tail.len(), 800 * 2);
    assert!(tail.iter().all(|&b| b == 0));
    // offset out of band, unsupported mode
    let err = demod_chunk(&sess, 0.0, 0.1, 150_000.0, "nfm", None).unwrap_err();
    assert_eq!(err.detail(), "VFO поза смугою IQ-файлу");
    let err = demod_chunk(&sess, 0.0, 0.1, 0.0, "fm", None).unwrap_err();
    assert_eq!(err.detail(), "режим fm не підтримується для IQ-плеєра");

    // scan_file finds the +20 kHz tone
    let scan = scan_file(&sess, 1024, 10.0).unwrap();
    assert_eq!(scan["fft"], json!(1024));
    assert_eq!(scan["threshold_db"], json!(10.0));
    assert_eq!(scan["sample_rate"], json!(240_000.0));
    assert_eq!(scan["center_freq"], json!(145_500_000.0));
    let sigs = scan["signals"].as_array().unwrap();
    assert!(!sigs.is_empty());
    let first = &sigs[0];
    let off = first["offset_hz"].as_f64().unwrap();
    assert!((off - 20_000.0).abs() < 500.0, "scan offset={off}");
    assert!(first["db"].as_f64().unwrap() >= 10.0);
    assert!(first["bandwidth_hz"].as_f64().unwrap() > 0.0);
    assert!(
        (first["freq_hz"].as_f64().unwrap() - (145_500_000.0 + off)).abs() < 1e-6
    );
    // dedupe spacing: picked offsets at least max(8 bins, 8 kHz) apart
    for i in 0..sigs.len() {
        for j in i + 1..sigs.len() {
            let a = sigs[i]["offset_hz"].as_f64().unwrap();
            let b = sigs[j]["offset_hz"].as_f64().unwrap();
            assert!((a - b).abs() >= 8000.0);
        }
    }
    // center_freq 0 -> freq_hz null
    let sess0 = register_upload("tonetok0", &p, "tone0.cu8", "cu8", 240_000, 0.0).unwrap();
    let scan0 = scan_file(&sess0, 1024, 10.0).unwrap();
    assert!(scan0["signals"][0]["freq_hz"].is_null());
    // no threshold candidates when threshold is unreachable
    let none = scan_file(&sess, 1024, 1000.0).unwrap();
    assert_eq!(none["signals"].as_array().unwrap().len(), 0);
    assert_eq!(none["center_freq"], json!(145_500_000.0));
    reset_sessions_for_tests();
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn scan_file_tiny_input_returns_empty() {
    let _g = lock();
    reset_sessions_for_tests();
    let dir = temp_dir("tiny_scan");
    let iqdir = _iq_dir(&dir);
    let p = iqdir.join("short.cu8");
    std::fs::write(&p, vec![127u8; 32]).unwrap(); // 16 samples
    let sess = register_upload("shorttok", &p, "short.cu8", "cu8", 240_000, 1_000_000.0).unwrap();
    let scan = scan_file(&sess, 4096, 10.0).unwrap();
    assert_eq!(scan["fft"], json!(4096));
    assert_eq!(scan["threshold_db"], json!(10.0));
    assert_eq!(scan["sample_rate"], json!(240_000.0));
    assert_eq!(scan["center_freq"], json!(1_000_000.0));
    assert!(scan["signals"].is_array());
    // unreachable threshold -> no signals
    let scan_none = scan_file(&sess, 4096, 1000.0).unwrap();
    assert!(scan_none["signals"].as_array().unwrap().is_empty());
    // spectrum still works on the short padded file
    let sp = spectrum_frame(&sess, 0.0, 256, 4, true).unwrap();
    assert_eq!(decode_b64(&sp).len(), 256);
    let wf = waterfall_frame(&sess, 16, 256, 1, true).unwrap();
    assert_eq!(decode_b64(&wf).len(), 16 * 256);
    reset_sessions_for_tests();
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn parity_with_python_reference() {
    let _g = lock();
    let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    let root = manifest.parent().unwrap().to_path_buf();
    let python = std::env::var("SDRSCAN_PYTHON")
        .map(PathBuf::from)
        .unwrap_or_else(|_| {
            root.join("server")
                .join("windows")
                .join(".venv")
                .join("Scripts")
                .join("python.exe")
        });
    let core = root.join("server").join("core");
    if !python.is_file() || !core.join("app").join("iq.py").is_file() {
        eprintln!(
            "skip parity test: reference python/venv not found at {}",
            python.display()
        );
        return;
    }
    reset_sessions_for_tests();
    let dir = temp_dir("parity");
    let iq_path = dir.join("parity.iq");
    write_tone_cu8(
        &iq_path,
        240_000,
        0.25,
        &[(20_000.0, 0.45), (-35_000.0, 0.15)],
        0.04,
    );
    let script = dir.join("reference.py");
    let script_text = r#"
import json, sys
from pathlib import Path
from app import iq as e

path = Path(sys.argv[1])
sess = e.register_upload("tok", path, "parity.iq", "cu8", 240000, 145500000)
out = {}
out["spectrum"] = [
    e.spectrum_frame(sess, 0.0, 256, 4, True),
    e.spectrum_frame(sess, 0.03, 512, 8, False),
    e.spectrum_frame(sess, 0.12, 1024, 8, True),
]
out["waterfall"] = e.waterfall_frame(sess, 24, 256, 8, True)
audio = {}
for mode in ("am", "nfm", "wfm", "usb", "lsb"):
    pcm = e.demod_chunk(sess, 0.0, 0.2, 20000.0, mode, None)
    audio[mode] = pcm.hex()
pcm = e.demod_chunk(sess, 0.02, 0.15, -10000.0, "nfm", 12000.0)
audio["nfm_bw"] = pcm.hex()
out["audio"] = audio
out["scan"] = e.scan_file(sess, 1024, 10.0)
print(json.dumps(out))
"#;
    std::fs::write(&script, script_text).unwrap();
    let output = Command::new(&python)
        .arg(&script)
        .arg(&iq_path)
        .env("PYTHONPATH", &core)
        .env("PYTHONIOENCODING", "utf-8")
        .output()
        .expect("run reference python");
    assert!(
        output.status.success(),
        "python failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let stdout = String::from_utf8_lossy(&output.stdout);
    let reference: Value = serde_json::from_str(stdout.trim()).expect("reference json");

    let sess = register_upload("rusttok", &iq_path, "parity.iq", "cu8", 240_000, 145_500_000.0).unwrap();
    let close = |a: f64, b: f64, tol: f64, what: &str| {
        let bound = tol * (1.0 + a.abs().max(b.abs()));
        assert!(
            (a - b).abs() <= bound,
            "{what}: rust={a} python={b} diff={}",
            (a - b).abs()
        );
    };

    // spectrum frames
    let ref_sp = reference["spectrum"].as_array().unwrap();
    let mine_sp = vec![
        spectrum_frame(&sess, 0.0, 256, 4, true).unwrap(),
        spectrum_frame(&sess, 0.03, 512, 8, false).unwrap(),
        spectrum_frame(&sess, 0.12, 1024, 8, true).unwrap(),
    ];
    for (i, (mine, py)) in mine_sp.iter().zip(ref_sp.iter()).enumerate() {
        for key in ["fft", "sample_rate", "span_hz", "center_freq", "lo", "hi"] {
            assert_eq!(mine[key], py[key], "spectrum[{i}].{key}");
        }
        assert_eq!(mine["time"], py["time"]);
        for key in ["noise_db", "peak_db", "peak_offset_hz"] {
            close(
                mine[key].as_f64().unwrap(),
                py[key].as_f64().unwrap(),
                1e-5,
                &format!("spectrum[{i}].{key}"),
            );
        }
        let mb = decode_b64(mine);
        let pb = decode_b64(py);
        assert_eq!(mb.len(), pb.len());
        let mut max_diff = 0i32;
        let mut ndiff = 0usize;
        for (a, b) in mb.iter().zip(pb.iter()) {
            let d = (*a as i32 - *b as i32).abs();
            if d != 0 {
                ndiff += 1;
            }
            max_diff = max_diff.max(d);
        }
        eprintln!(
            "parity spectrum[{i}]: bins={} differing={} max_diff={max_diff}",
            mb.len(),
            ndiff
        );
        assert!(max_diff <= 1, "spectrum[{i}] max bin diff {max_diff}");
        assert!(
            ndiff <= mb.len() / 50,
            "spectrum[{i}] too many differing bins: {ndiff}/{}",
            mb.len()
        );
    }

    // waterfall
    let mine_wf = waterfall_frame(&sess, 24, 256, 8, true).unwrap();
    let py_wf = &reference["waterfall"];
    for key in ["rows", "fft", "sample_rate", "center_freq", "lo", "hi", "noise_db"] {
        assert_eq!(mine_wf[key], py_wf[key], "waterfall.{key}");
    }
    let mb = decode_b64(&mine_wf);
    let pb = decode_b64(py_wf);
    assert_eq!(mb.len(), pb.len());
    let mut max_diff = 0i32;
    let mut ndiff = 0usize;
    for (a, b) in mb.iter().zip(pb.iter()) {
        let d = (*a as i32 - *b as i32).abs();
        if d != 0 {
            ndiff += 1;
        }
        max_diff = max_diff.max(d);
    }
    eprintln!(
        "parity waterfall: pixels={} differing={} max_diff={max_diff}",
        mb.len(),
        ndiff
    );
    assert!(max_diff <= 1, "waterfall max pixel diff {max_diff}");
    assert!(
        ndiff <= mb.len() / 50,
        "waterfall too many differing pixels: {ndiff}/{}",
        mb.len()
    );

    // demodulated audio
    let py_audio = reference["audio"].as_object().unwrap();
    let mut mine_audio: Vec<(String, Vec<u8>)> = vec![
        ("am".into(), demod_chunk(&sess, 0.0, 0.2, 20_000.0, "am", None).unwrap()),
        ("nfm".into(), demod_chunk(&sess, 0.0, 0.2, 20_000.0, "nfm", None).unwrap()),
        ("wfm".into(), demod_chunk(&sess, 0.0, 0.2, 20_000.0, "wfm", None).unwrap()),
        ("usb".into(), demod_chunk(&sess, 0.0, 0.2, 20_000.0, "usb", None).unwrap()),
        ("lsb".into(), demod_chunk(&sess, 0.0, 0.2, 20_000.0, "lsb", None).unwrap()),
        (
            "nfm_bw".into(),
            demod_chunk(&sess, 0.02, 0.15, -10_000.0, "nfm", Some(12_000.0)).unwrap(),
        ),
    ];
    mine_audio.sort_by(|a, b| a.0.cmp(&b.0));
    for (name, mbytes) in &mine_audio {
        let pbytes = hex_to_bytes(py_audio.get(name).unwrap().as_str().unwrap());
        assert_eq!(mbytes.len(), pbytes.len(), "audio {name} length");
        let ms = pcm_i16(mbytes);
        let ps = pcm_i16(&pbytes);
        let mut max_diff = 0i32;
        let mut ndiff = 0usize;
        for (a, b) in ms.iter().zip(ps.iter()) {
            let d = (*a as i32 - *b as i32).abs();
            if d != 0 {
                ndiff += 1;
            }
            max_diff = max_diff.max(d);
        }
        eprintln!(
            "parity audio {name}: samples={} differing={} max_diff={max_diff}",
            ms.len(),
            ndiff
        );
        assert!(max_diff <= 2, "audio {name} max sample diff {max_diff}");
        assert!(
            ndiff <= ms.len() / 20,
            "audio {name} too many differing samples {ndiff}/{}",
            ms.len()
        );
    }

    // scan
    let mine_scan = scan_file(&sess, 1024, 10.0).unwrap();
    let py_scan = &reference["scan"];
    for key in ["fft", "threshold_db", "sample_rate", "center_freq"] {
        assert_eq!(mine_scan[key], py_scan[key], "scan.{key}");
    }
    let ms = mine_scan["signals"].as_array().unwrap();
    let ps = py_scan["signals"].as_array().unwrap();
    eprintln!(
        "parity scan: rust_signals={} python_signals={}",
        ms.len(),
        ps.len()
    );
    assert_eq!(ms.len(), ps.len(), "scan signal count");
    for (i, (m, p)) in ms.iter().zip(ps.iter()).enumerate() {
        close(
            m["offset_hz"].as_f64().unwrap(),
            p["offset_hz"].as_f64().unwrap(),
            1e-6,
            &format!("scan[{i}].offset_hz"),
        );
        close(
            m["db"].as_f64().unwrap(),
            p["db"].as_f64().unwrap(),
            2e-2,
            &format!("scan[{i}].db"),
        );
        close(
            m["bandwidth_hz"].as_f64().unwrap(),
            p["bandwidth_hz"].as_f64().unwrap(),
            1e-3,
            &format!("scan[{i}].bandwidth_hz"),
        );
        assert_eq!(m["freq_hz"].is_null(), p["freq_hz"].is_null());
        if !p["freq_hz"].is_null() {
            close(
                m["freq_hz"].as_f64().unwrap(),
                p["freq_hz"].as_f64().unwrap(),
                1e-6,
                &format!("scan[{i}].freq_hz"),
            );
        }
    }
    reset_sessions_for_tests();
    let _ = std::fs::remove_dir_all(&dir);
}
