//! CLI entrypoint for `fognas-provider` single-binary VPS data-plane server.

use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use clap::Parser;
use tokio::sync::{Notify, Semaphore};
use tokio_util::sync::CancellationToken;

use fognas_provider::catalog::FileCatalog;
use fognas_provider::relay::CutThroughRelayStore;
use fognas_provider::server::{
    build_router_with_v1, load_tls_config, serve_listener, ProviderState,
};
use fognas_provider::sync::{ProviderControlSync, ProviderSyncConfig, DEFAULT_PROTOCOLS};

#[derive(Debug, Parser)]
#[command(name = "fognas-provider", about = "FogNAS single-binary Rust VPS Provider & v2 Cut-Through Relay")]
struct Args {
    /// Storage root directory (compatible with `VPSAGG_FILE_ROOT` and Python `VPSAGG_PROVIDER_ROOT`).
    #[arg(long, env = "VPSAGG_FILE_ROOT")]
    root: Option<PathBuf>,

    /// Listen host (compatible with `VPSAGG_AGENT_HOST`, `VPSAGG_PROVIDER_BIND_HOST`, `VPSAGG_OVERLAY_HOST`).
    #[arg(long, env = "VPSAGG_AGENT_HOST")]
    host: Option<String>,

    /// Listen port (compatible with `VPSAGG_AGENT_PORT`, `VPSAGG_PROVIDER_BIND_PORT`, `VPSAGG_PROVIDER_PORT`).
    #[arg(long, env = "VPSAGG_AGENT_PORT")]
    port: Option<u16>,

    #[arg(long, env = "VPSAGG_NODE_ID")]
    node_id: Option<String>,

    #[arg(long, env = "VPSAGG_NODE_TOKEN")]
    node_token: Option<String>,

    #[arg(long, env = "VPSAGG_TRANSFER_TOKEN")]
    token: Option<String>,

    /// TLS cert file (compatible with `VPSAGG_TLS_CERT` and `VPSAGG_TLS_CERT_FILE`).
    #[arg(long, env = "VPSAGG_TLS_CERT")]
    tls_cert: Option<PathBuf>,

    /// TLS key file (compatible with `VPSAGG_TLS_KEY` and `VPSAGG_TLS_KEY_FILE`).
    #[arg(long, env = "VPSAGG_TLS_KEY")]
    tls_key: Option<PathBuf>,

    /// Optional control-plane URL (e.g. https://v.fogidc.com) to enable built-in
    /// 15s data-plane heartbeats & automatic manifest/inventory sync.
    #[arg(long, env = "VPSAGG_CONTROL_URL")]
    control_url: Option<String>,

    /// Advertised external base URL for this provider (e.g. https://<vps-host>:18444).
    #[arg(long, env = "VPSAGG_PROVIDER_ENDPOINT")]
    endpoint_base: Option<String>,

    /// Control-plane CA bundle (falls back to `SSL_CERT_FILE`).
    #[arg(long, env = "VPSAGG_CONTROL_CA_FILE")]
    control_ca_file: Option<PathBuf>,

    /// Provider private CA bundle for cross-VPS peer assembly (compatible with `VPSAGG_DATA_CA_FILE`).
    #[arg(long, env = "VPSAGG_PROVIDER_CA_FILE")]
    provider_ca_file: Option<PathBuf>,

    /// Optional canonical 64-hex release digest (compatible with `VPSAGG_RELEASE_SHA256`).
    #[arg(long, env = "VPSAGG_RELEASE_SHA256")]
    release_sha256: Option<String>,

    #[arg(long, env = "VPSAGG_PROVIDER_PROTOCOLS", default_value = DEFAULT_PROTOCOLS)]
    protocols: String,

    #[arg(long, env = "VPSAGG_NOMINAL_BANDWIDTH_MBPS")]
    max_bandwidth_mbps: Option<f64>,

    #[arg(long, env = "VPSAGG_HEARTBEAT_INTERVAL_SECS")]
    heartbeat_interval_secs: Option<u64>,

    #[arg(long, env = "VPSAGG_INVENTORY_SYNC_SECS")]
    inventory_sync_secs: Option<u64>,

    /// Bounded RAM budget for v2 cut-through relay chunks (64 MiB default fits 1H1G nodes safely).
    #[arg(long, env = "VPSAGG_RELAY_MAX_RAM_MIB", default_value_t = 64)]
    relay_max_ram_mib: u64,

    /// Disk spill cap for relay chunks once RAM is full; beyond it PUTs get HTTP 507 and
    /// the uploader backs off instead of filling the VPS disk while the NAS is slow/offline.
    #[arg(long, env = "VPSAGG_RELAY_MAX_SPILL_MIB", default_value_t = 2048)]
    relay_max_spill_mib: u64,

    /// Concurrent request cap (32 default prevents OOM under multi-MiB upload bursts on 1H1G nodes).
    #[arg(long, env = "VPSAGG_MAX_CONCURRENT_REQUESTS", default_value_t = 32)]
    max_concurrent_requests: usize,

    #[arg(long, env = "VPSAGG_CATALOG_REFRESH_SECS", default_value_t = 30)]
    catalog_refresh_secs: u64,

    #[arg(long)]
    allow_unauthenticated_loopback: bool,

    /// Python-compatible transport mode (`VPSAGG_PROVIDER_TRANSPORT_MODE`). Only
    /// `token_tls_gateway` (cleartext loopback hop behind stunnel/TLS gateway) is
    /// supported; Headscale `overlay` needs LocalAPI identity this binary lacks.
    #[arg(long, env = "VPSAGG_PROVIDER_TRANSPORT_MODE")]
    transport_mode: Option<String>,

    /// Data-plane state directory (same file layout as the Python data plane).
    #[arg(long, env = "VPSAGG_DATA_PLANE_STATE_ROOT")]
    state_root: Option<PathBuf>,

    /// Phase 3 v1 retirement: disable all v1 endpoints (`/agent/manifest`, `/agent/files/*`,
    /// `/agent/uploads/*` return 410 Gone) and skip local v1 file catalog scanning, serving
    /// `/agent/health` and `/agent/v2/relay/*` only.
    #[arg(long, env = "VPSAGG_DISABLE_V1", default_value_t = false)]
    disable_v1: bool,
}

/// Enforce the Python `token_tls_gateway` listener invariants before serving.
fn validate_transport_mode(
    mode: Option<&str>,
    addr: &SocketAddr,
    tls_enabled: bool,
    static_token: bool,
    allow_unauthenticated: bool,
    node_identity: bool,
) -> anyhow::Result<()> {
    match mode.map(str::trim).filter(|m| !m.is_empty()) {
        None => Ok(()),
        Some("token_tls_gateway") => {
            // The listener is the cleartext final hop of a TLS gateway: it must only be
            // reachable from the local host, and every request must carry a node-scoped
            // capability (no shared static token, no unauthenticated mode).
            if !addr.ip().is_loopback() {
                anyhow::bail!("token_tls_gateway requires a loopback bind address, got {addr}");
            }
            if tls_enabled {
                anyhow::bail!("token_tls_gateway terminates TLS in the gateway; do not configure native TLS");
            }
            if static_token || allow_unauthenticated {
                anyhow::bail!("token_tls_gateway forbids VPSAGG_TRANSFER_TOKEN and unauthenticated loopback");
            }
            if !node_identity {
                anyhow::bail!("token_tls_gateway requires VPSAGG_NODE_ID and VPSAGG_NODE_TOKEN");
            }
            Ok(())
        }
        Some("overlay") => anyhow::bail!(
            "overlay transport needs Headscale LocalAPI identity checks, which fognas-provider does not implement"
        ),
        Some(other) => anyhow::bail!("unsupported VPSAGG_PROVIDER_TRANSPORT_MODE: {other}"),
    }
}

fn non_empty_env(keys: &[&str]) -> Option<String> {
    for key in keys {
        if let Ok(val) = std::env::var(key) {
            let trimmed = val.trim();
            if !trimmed.is_empty() {
                return Some(trimmed.to_string());
            }
        }
    }
    None
}

fn resolve_provider_root(explicit: Option<PathBuf>) -> PathBuf {
    explicit
        .filter(|p| !p.as_os_str().is_empty())
        .or_else(|| non_empty_env(&["VPSAGG_PROVIDER_ROOT"]).map(PathBuf::from))
        .unwrap_or_else(|| PathBuf::from("./shared"))
}

fn resolve_bind_host(explicit: Option<String>) -> String {
    explicit
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .or_else(|| non_empty_env(&["VPSAGG_PROVIDER_BIND_HOST", "VPSAGG_OVERLAY_HOST"]))
        .unwrap_or_else(|| "127.0.0.1".to_string())
}

fn resolve_bind_port(explicit: Option<u16>) -> u16 {
    if let Some(p) = explicit {
        return p;
    }
    for key in &["VPSAGG_PROVIDER_BIND_PORT", "VPSAGG_PROVIDER_PORT"] {
        if let Ok(raw) = std::env::var(key) {
            if let Ok(port) = raw.trim().parse::<u16>() {
                return port;
            }
        }
    }
    18180
}

fn resolve_optional_path(explicit: Option<PathBuf>, fallback_keys: &[&str]) -> Option<PathBuf> {
    explicit
        .filter(|p| !p.as_os_str().is_empty())
        .or_else(|| non_empty_env(fallback_keys).map(PathBuf::from))
}

fn resolve_secs(explicit: Option<u64>, fallback_keys: &[&str], default: u64) -> u64 {
    if let Some(v) = explicit {
        return v;
    }
    for key in fallback_keys {
        if let Ok(raw) = std::env::var(key) {
            if let Ok(v) = raw.trim().parse::<f64>() {
                if v.is_finite() && v > 0.0 {
                    return v.round() as u64;
                }
            }
        }
    }
    default
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "fognas_provider=info".into()),
        )
        .init();

    // Install ring crypto provider for rustls 0.23
    let _ = rustls::crypto::ring::default_provider().install_default();

    let args = Args::parse();
    let root = resolve_provider_root(args.root);
    let host = resolve_bind_host(args.host);
    let port = resolve_bind_port(args.port);
    let tls_cert = resolve_optional_path(args.tls_cert, &["VPSAGG_TLS_CERT_FILE"]);
    let tls_key = resolve_optional_path(args.tls_key, &["VPSAGG_TLS_KEY_FILE"]);
    let control_ca_file = resolve_optional_path(args.control_ca_file, &["SSL_CERT_FILE"]);
    let provider_ca_file = resolve_optional_path(args.provider_ca_file, &["VPSAGG_DATA_CA_FILE"]);
    let heartbeat_secs = resolve_secs(
        args.heartbeat_interval_secs,
        &["VPSAGG_DATA_PLANE_HEARTBEAT_SECONDS"],
        15,
    );
    let inventory_sync_secs = resolve_secs(
        args.inventory_sync_secs,
        &["VPSAGG_PROVIDER_SYNC_SECONDS", "VPSAGG_INVENTORY_INTERVAL_SECONDS"],
        30,
    );

    let addr: SocketAddr = format!("{host}:{port}").parse()?;
    if args.allow_unauthenticated_loopback && !addr.ip().is_loopback() {
        anyhow::bail!("--allow-unauthenticated-loopback is only valid on loopback addresses");
    }
    let has_node_identity = args.node_id.as_deref().is_some_and(|v| !v.trim().is_empty())
        && args.node_token.as_deref().is_some_and(|v| !v.trim().is_empty());
    validate_transport_mode(
        args.transport_mode.as_deref(),
        &addr,
        tls_cert.is_some() || tls_key.is_some(),
        args.token.as_deref().is_some_and(|v| !v.trim().is_empty()),
        args.allow_unauthenticated_loopback,
        has_node_identity,
    )?;

    let catalog = Arc::new(FileCatalog::new(root.clone())?);
    if !args.disable_v1 {
        catalog.refresh();
    }
    let relay = Arc::new(CutThroughRelayStore::new(
        root.join(".fognas_relay"),
        args.relay_max_ram_mib.saturating_mul(1024 * 1024),
    )
    .with_max_spill_bytes(args.relay_max_spill_mib.saturating_mul(1024 * 1024)));

    let cancel = CancellationToken::new();

    // Background periodic catalog refresh (v1 only) & relay TTL reaper
    let cat_bg = Arc::clone(&catalog);
    let relay_bg = Arc::clone(&relay);
    let refresh_every = Duration::from_secs(args.catalog_refresh_secs.max(5));
    let cancel_bg = cancel.clone();
    let disable_v1_bg = args.disable_v1;
    tokio::spawn(async move {
        let mut interval = tokio::time::interval(refresh_every);
        loop {
            tokio::select! {
                _ = cancel_bg.cancelled() => break,
                _ = interval.tick() => {
                    if !disable_v1_bg {
                        let c = Arc::clone(&cat_bg);
                        let _ = tokio::task::spawn_blocking(move || c.refresh()).await;
                    }
                    relay_bg.reap_expired();
                }
            }
        }
    });

    // Optional built-in Control-Plane data-plane heartbeat & inventory sync
    let inventory_notify = match (
        args.control_url.as_deref().map(str::trim).filter(|s| !s.is_empty()),
        args.node_id.as_deref().map(str::trim).filter(|s| !s.is_empty()),
        args.node_token.as_deref().map(str::trim).filter(|s| !s.is_empty()),
    ) {
        (Some(control_url), Some(node_id), Some(node_token)) => {
            let endpoint_base = args
                .endpoint_base
                .as_deref()
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(ToOwned::to_owned)
                .unwrap_or_else(|| {
                    let scheme = if tls_cert.is_some() { "https" } else { "http" };
                    format!("{scheme}://{host}:{port}")
                });
            let sync = Arc::new(ProviderControlSync::new(ProviderSyncConfig {
                control_url: control_url.to_string(),
                provider_id: node_id.to_string(),
                node_token: node_token.to_string(),
                endpoint_base,
                protocols: args.protocols.clone(),
                max_bandwidth_mbps: args.max_bandwidth_mbps,
                control_ca_file: control_ca_file.clone(),
                release_sha256: args.release_sha256.clone(),
                heartbeat_interval: Duration::from_secs(heartbeat_secs.max(5)),
                inventory_interval: Duration::from_secs(inventory_sync_secs.max(10)),
                state_root: args.state_root.clone().filter(|p| !p.as_os_str().is_empty()),
            })?);
            let notify = Arc::new(Notify::new());
            let sync_cat = Arc::clone(&catalog);
            let sync_notify = Arc::clone(&notify);
            let sync_cancel = cancel.clone();
            tracing::info!(
                control_url,
                provider_id = node_id,
                release_sha256 = %sync.release_sha256(),
                "enabled built-in provider control-plane heartbeat & inventory sync"
            );
            tokio::spawn(async move {
                sync.run_background(sync_cat, sync_notify, sync_cancel).await;
            });
            Some(notify)
        }
        _ => None,
    };

    let tls_config = match (&tls_cert, &tls_key) {
        (Some(cert), Some(key)) => Some(load_tls_config(cert, key)?),
        (None, None) => None,
        _ => anyhow::bail!("--tls-cert and --tls-key must be provided together"),
    };

    let mut peer_http_builder = reqwest::Client::builder()
        .no_proxy()
        .timeout(Duration::from_secs(60))
        .redirect(reqwest::redirect::Policy::none());
    if let Some(ca_path) = &provider_ca_file {
        if !ca_path.is_file() {
            anyhow::bail!("configured provider CA bundle does not exist: {}", ca_path.display());
        }
        let pem = std::fs::read(ca_path)?;
        for cert in reqwest::Certificate::from_pem_bundle(&pem)? {
            peer_http_builder = peer_http_builder.add_root_certificate(cert);
        }
    }

    let state = Arc::new(ProviderState {
        catalog: Arc::clone(&catalog),
        relay,
        node_id: args.node_id,
        node_token: args.node_token,
        static_token: args.token,
        allow_unauthenticated: args.allow_unauthenticated_loopback,
        health_instance: Some(format!("fognas-provider-rs:{}", std::process::id())),
        peer_http: peer_http_builder.build()?,
        concurrency_limit: Arc::new(Semaphore::new(args.max_concurrent_requests.clamp(1, 512))),
        inventory_notify,
    });

    tracing::info!(
        root = %root.display(),
        %addr,
        files = catalog.len(),
        v1_enabled = !args.disable_v1,
        relay_max_ram_mib = args.relay_max_ram_mib,
        max_concurrent_requests = args.max_concurrent_requests,
        provider_ca_file = ?provider_ca_file,
        "starting fognas-provider"
    );
    let result = serve_listener(addr, build_router_with_v1(state, !args.disable_v1), tls_config).await;
    cancel.cancel();
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;

    static ENV_LOCK: Mutex<()> = Mutex::new(());

    #[test]
    fn resolves_existing_vps_provider_env_vars() {
        let _guard = ENV_LOCK.lock().unwrap();
        let keys = [
            "VPSAGG_PROVIDER_ROOT",
            "VPSAGG_OVERLAY_HOST",
            "VPSAGG_PROVIDER_BIND_HOST",
            "VPSAGG_PROVIDER_PORT",
            "VPSAGG_PROVIDER_BIND_PORT",
            "VPSAGG_TLS_CERT_FILE",
            "VPSAGG_TLS_KEY_FILE",
            "VPSAGG_DATA_CA_FILE",
            "VPSAGG_DATA_PLANE_HEARTBEAT_SECONDS",
            "VPSAGG_PROVIDER_SYNC_SECONDS",
        ];
        let saved: Vec<_> = keys.iter().map(|k| (*k, std::env::var(k).ok())).collect();
        for k in keys {
            std::env::remove_var(k);
        }

        std::env::set_var("VPSAGG_PROVIDER_ROOT", "/srv/fognas-provider");
        std::env::set_var("VPSAGG_OVERLAY_HOST", "127.0.0.1");
        std::env::set_var("VPSAGG_PROVIDER_PORT", "18180");
        std::env::set_var("VPSAGG_TLS_CERT_FILE", "/etc/fognas-provider/server.crt");
        std::env::set_var("VPSAGG_TLS_KEY_FILE", "/etc/fognas-provider/server.key");
        std::env::set_var("VPSAGG_DATA_CA_FILE", "/etc/fognas-provider/ca.crt");
        std::env::set_var("VPSAGG_DATA_PLANE_HEARTBEAT_SECONDS", "20.0");
        std::env::set_var("VPSAGG_PROVIDER_SYNC_SECONDS", "45");

        assert_eq!(resolve_provider_root(None), PathBuf::from("/srv/fognas-provider"));
        assert_eq!(resolve_bind_host(None), "127.0.0.1");
        assert_eq!(resolve_bind_port(None), 18180);
        assert_eq!(
            resolve_optional_path(None, &["VPSAGG_TLS_CERT_FILE"]),
            Some(PathBuf::from("/etc/fognas-provider/server.crt"))
        );
        assert_eq!(
            resolve_optional_path(None, &["VPSAGG_TLS_KEY_FILE"]),
            Some(PathBuf::from("/etc/fognas-provider/server.key"))
        );
        assert_eq!(
            resolve_optional_path(None, &["VPSAGG_DATA_CA_FILE"]),
            Some(PathBuf::from("/etc/fognas-provider/ca.crt"))
        );
        assert_eq!(resolve_secs(None, &["VPSAGG_DATA_PLANE_HEARTBEAT_SECONDS"], 15), 20);
        assert_eq!(resolve_secs(None, &["VPSAGG_PROVIDER_SYNC_SECONDS"], 30), 45);

        for (k, v) in saved {
            match v {
                Some(val) => std::env::set_var(k, val),
                None => std::env::remove_var(k),
            }
        }
    }

    #[test]
    fn token_tls_gateway_enforces_python_listener_invariants() {
        let lo: SocketAddr = "127.0.0.1:18180".parse().unwrap();
        let public: SocketAddr = "0.0.0.0:18180".parse().unwrap();
        let mode = Some("token_tls_gateway");
        assert!(validate_transport_mode(mode, &lo, false, false, false, true).is_ok());
        assert!(validate_transport_mode(mode, &public, false, false, false, true).is_err());
        assert!(validate_transport_mode(mode, &lo, true, false, false, true).is_err());
        assert!(validate_transport_mode(mode, &lo, false, true, false, true).is_err());
        assert!(validate_transport_mode(mode, &lo, false, false, true, true).is_err());
        assert!(validate_transport_mode(mode, &lo, false, false, false, false).is_err());
        assert!(validate_transport_mode(Some("overlay"), &lo, false, false, false, true).is_err());
        assert!(validate_transport_mode(Some("bogus"), &lo, false, false, false, true).is_err());
        assert!(validate_transport_mode(None, &public, true, true, false, false).is_ok());
    }
}
