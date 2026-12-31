// SPDX-License-Identifier: GPL-3.0-or-later
//! WebSocket fan-out with per-client buffering. Port of hub.py.
use chrono::{DateTime, SecondsFormat, Utc};
use serde_json::Value;
use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use tokio::sync::watch;

const QUEUE_MAX: usize = 256;

#[derive(Clone)]
pub enum Out {
    Text(Arc<String>),
    Bin(Arc<Vec<u8>>),
}

pub struct Client {
    pub id: u64,
    pub address: String,
    pub connected_at: DateTime<Utc>,
    queue: Mutex<VecDeque<Out>>,
    closed: AtomicBool,
    watch_tx: watch::Sender<u64>,
    /// Live spectrum frames can be paused per client (inactive Spectrum tab):
    /// the server then skips them for this client, saving traffic and CPU.
    wants_spectrum: AtomicBool,
}

impl Client {
    pub fn new(id: u64, address: String) -> Arc<Self> {
        let (watch_tx, _) = watch::channel(0u64);
        Arc::new(Self {
            id,
            address,
            connected_at: Utc::now(),
            queue: Mutex::new(VecDeque::with_capacity(QUEUE_MAX)),
            closed: AtomicBool::new(false),
            watch_tx,
            wants_spectrum: AtomicBool::new(true),
        })
    }

    pub fn subscribe(&self) -> watch::Receiver<u64> {
        self.watch_tx.subscribe()
    }

    pub fn set_wants_spectrum(&self, on: bool) {
        self.wants_spectrum.store(on, Ordering::Relaxed);
    }

    pub fn wants_spectrum(&self) -> bool {
        self.wants_spectrum.load(Ordering::Relaxed)
    }

    fn push(&self, item: Out) {
        if self.closed.load(Ordering::Acquire) {
            return;
        }
        {
            let mut q = self.queue.lock().unwrap();
            while q.len() >= QUEUE_MAX {
                q.pop_front();
            }
            q.push_back(item);
        }
        let next = *self.watch_tx.borrow() + 1;
        let _ = self.watch_tx.send(next);
    }

    pub fn send_json(&self, v: &Value) {
        self.push(Out::Text(Arc::new(compact_json(v))));
    }

    pub fn send_text(&self, s: String) {
        self.push(Out::Text(Arc::new(s)));
    }

    pub fn send_bytes(&self, data: Vec<u8>) {
        self.push(Out::Bin(Arc::new(data)));
    }

    pub fn try_pop(&self) -> Option<Out> {
        self.queue.lock().unwrap().pop_front()
    }

    pub fn is_closed(&self) -> bool {
        self.closed.load(Ordering::Acquire)
    }

    pub fn close(&self) {
        self.closed.store(true, Ordering::Release);
        let next = *self.watch_tx.borrow() + 1;
        let _ = self.watch_tx.send(next);
    }

    pub fn connected_at_iso(&self) -> String {
        self.connected_at.to_rfc3339_opts(SecondsFormat::Micros, true)
    }
}

pub fn compact_json(v: &Value) -> String {
    serde_json::to_string(v).unwrap_or_else(|_| "null".into())
}

pub struct Hub {
    clients: Mutex<Vec<Arc<Client>>>,
    next_id: AtomicU64,
}

impl Hub {
    pub fn new() -> Self {
        Self { clients: Mutex::new(Vec::new()), next_id: AtomicU64::new(1) }
    }

    pub fn new_client(&self, address: String) -> Arc<Client> {
        let id = self.next_id.fetch_add(1, Ordering::Relaxed);
        Client::new(id, address)
    }

    pub fn add(&self, client: Arc<Client>) {
        self.clients.lock().unwrap().push(client);
    }

    pub fn discard(&self, id: u64) {
        self.clients.lock().unwrap().retain(|c| c.id != id);
    }

    pub fn online(&self) -> usize {
        self.clients.lock().unwrap().len()
    }

    pub fn snapshot(&self) -> Vec<Arc<Client>> {
        let mut v = self.clients.lock().unwrap().clone();
        v.sort_by_key(|c| c.connected_at);
        v
    }

    pub fn clients_json(&self) -> Vec<Value> {
        self.snapshot()
            .iter()
            .map(|c| serde_json::json!({"address": c.address, "connected_at": c.connected_at_iso()}))
            .collect()
    }

    pub fn set_client_spectrum(&self, id: u64, on: bool) {
        for c in self.snapshot() {
            if c.id == id {
                c.set_wants_spectrum(on);
            }
        }
    }

    /// True while at least one connected client is showing its Spectrum tab.
    pub fn any_wants_spectrum(&self) -> bool {
        self.clients
            .lock()
            .unwrap()
            .iter()
            .any(|c| c.wants_spectrum())
    }

    pub fn publish_json(&self, v: &Value) {
        let clients = self.snapshot();
        let is_spectrum = v.get("type").and_then(|t| t.as_str()) == Some("spectrum");
        if is_spectrum && !clients.iter().any(|c| c.wants_spectrum()) {
            return;
        }
        let text = Arc::new(compact_json(v));
        for c in clients {
            if is_spectrum && !c.wants_spectrum() {
                continue;
            }
            c.push(Out::Text(text.clone()));
        }
    }

    pub fn publish_audio(&self, meta: Value, pcm: &[u8]) {
        let text = Arc::new(compact_json(&meta));
        let bin = Arc::new(pcm.to_vec());
        for c in self.snapshot() {
            c.push(Out::Text(text.clone()));
            c.push(Out::Bin(bin.clone()));
        }
    }
}

impl Default for Hub {
    fn default() -> Self {
        Self::new()
    }
}
