//! FogNAS single-binary Rust Node Agent (drop-in replacement for `agent/vpsagg_agent.py`).
//!
//! Features:
//! - Compatible with `/etc/vpsaggregation-agent/config.json` and `VPSAGG_*` environment variables
//! - Atomic `0600` token/state persistence (`state.json`) & one-shot enrollment via `X-API-Key`
//! - Pure-Rust Linux `/proc` telemetry (CPU, RAM, loadavg, TCP/UDP sockets, interface byte delta)
//! - Multi-volume Synology storage telemetry (`VPSAGG_DISK_PATHS=volume1=/volume1,volume2=/volume2,...`)
//! - Structured capability sync (`PUT /api/nodes/{id}/capabilities/{type}/{key}`)
//! - Security-hardened: deliberately omits remote shell execution (`remote_exec`).

pub mod client;
pub mod config;
pub mod metrics;

pub const AGENT_VERSION: &str = "0.5.0-rs";
