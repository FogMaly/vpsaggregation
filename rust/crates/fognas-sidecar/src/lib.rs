//! FogNAS Pure-Rust Desktop Engine & Daemon (`fognas-sidecar`):
//! - Automatic FGMB v1 Micro-Bundle packing for small files (<= 2 MiB)
//! - Multi-file concurrent uploads (single_relay, multi_node, and v2 cut-through relay)
//! - Multi-source downloads via `fognas-consumer` (Global Lane Pool + Preemptive Tail Racing)
//! - Full `fognasd`-compatible desktop runtime (`DesktopRuntime`) + SSE live events +
//!   `%APPDATA%\FogNAS` JSON state persistence for both Electron and Tauri v2!

pub mod api;
pub mod daemon_http;
pub mod downloads;
pub mod events;
pub mod fetches;
pub mod runtime;
pub mod store;
pub mod uploader;
