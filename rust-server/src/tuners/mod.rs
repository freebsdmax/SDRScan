// SPDX-License-Identifier: GPL-3.0-or-later
//! SDR device backends and factory (Windows port subset).
pub mod base;
pub mod discovery;
pub(crate) mod fastdecim;
pub mod fobos;
pub mod hackrf;
pub mod mock;
pub mod multi;
pub mod rtlsdr;
pub mod rtltcp;
pub mod sdrplay;

use crate::config;
use base::SdrDevice;
use std::sync::Arc;

pub use discovery::{
    create_devices, find_rtl_tcp_exe, parse_rtl_endpoints, AutoDiscovery, DiscoveryHandle,
    RtlProcessManager,
};

pub(crate) fn rtl_gain_tenths(cfg: &config::Config) -> Option<i32> {
    cfg.rtl_gain.map(|g| (g * 10.0).round_ties_even() as i32)
}

/// Optional RTL-SDR frequency correction from `SDRSCAN_RTL_PPM` (default 0).
pub(crate) fn rtl_ppm() -> i32 {
    std::env::var("SDRSCAN_RTL_PPM")
        .ok()
        .and_then(|s| s.trim().replace(',', ".").parse::<f64>().ok())
        .filter(|v| v.is_finite())
        .map(|v| v.round_ties_even() as i32)
        .unwrap_or(0)
}

/// Create the SDR device for the configured backend (plus the background
/// discovery handle when auto/endpoints watchers were started).
pub async fn create_device(
    kind: Option<&str>,
) -> (Arc<dyn SdrDevice>, String, Option<Arc<DiscoveryHandle>>) {
    create_devices(kind).await
}
