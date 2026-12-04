//! FogNAS single-binary Rust Consumer daemon (Synology NAS / Linux / Windows receiver).

pub mod commands;
pub mod control;
pub mod fetcher;
pub mod landing_audit;
pub mod relay_v2;
pub mod relay_v2_send;
pub mod runner;
