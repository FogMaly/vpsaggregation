//! Single-binary async Rust FogNAS Provider server:
//! - 100% compatible with v1 `/agent/files/*`, `/agent/manifest`, `/agent/uploads/*`
//! - Native rustls TLS termination (no dual-process Python TLS proxy)
//! - v2 Cut-Through Micro-Chunk Relay with bounded RAM ring buffer, disk spill, and long-poll wakeup

pub mod catalog;
pub mod relay;
pub mod server;
pub mod sync;
