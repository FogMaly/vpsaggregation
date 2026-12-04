//! CLI entrypoint for `fognas-sidecar` (supports BOTH `--mode sidecar` for Electron
//! AND `--mode daemon` as a standalone pure-Rust `fognasd` desktop daemon!).

use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::Arc;

use clap::Parser;
use rand::RngCore;
use tokio_util::sync::CancellationToken;

use fognas_sidecar::api::{build_sidecar_router, SidecarState};
use fognas_sidecar::daemon_http::build_desktop_daemon_router;
use fognas_sidecar::runtime::DesktopRuntime;
use fognas_sidecar::store::{default_data_home, DesktopStore};

#[derive(Debug, Parser)]
#[command(
    name = "fognas-sidecar",
    about = "FogNAS Rust desktop transfer sidecar & standalone desktop daemon"
)]
struct Args {
    /// Operating mode: `sidecar` (Electron transfer engine) or `daemon` (full pure-Rust desktop daemon).
    #[arg(long, default_value = "sidecar")]
    mode: String,

    #[arg(long, default_value = "127.0.0.1")]
    host: String,

    #[arg(long, default_value_t = 0)]
    port: u16,

    #[arg(long, env = "FOGNAS_SIDECAR_TOKEN")]
    auth_token: Option<String>,

    /// Data directory for `--mode daemon` (defaults to %APPDATA%/FogNAS or ~/.fognas).
    #[arg(long, env = "FOGNAS_HOME")]
    home: Option<PathBuf>,
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_writer(std::io::stderr)
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "fognas_sidecar=info".into()),
        )
        .init();

    let _ = rustls::crypto::ring::default_provider().install_default();
    let args = Args::parse();

    let addr: SocketAddr = format!("{}:{}", args.host, args.port).parse()?;
    if !addr.ip().is_loopback() {
        anyhow::bail!("fognas-sidecar must bind to loopback only (127.0.0.1 or ::1)");
    }

    let token = args.auth_token.unwrap_or_else(|| {
        let mut bytes = [0u8; 24];
        rand::thread_rng().fill_bytes(&mut bytes);
        hex::encode(bytes)
    });

    let listener = tokio::net::TcpListener::bind(addr).await?;
    let bound = listener.local_addr()?;

    if args.mode.eq_ignore_ascii_case("daemon") {
        let home = args.home.unwrap_or_else(default_data_home);
        let store = DesktopStore::new(home)?;
        let runtime = DesktopRuntime::new(store, bound.port());
        let cancel = CancellationToken::new();
        runtime.spawn_background_loops(cancel.clone());

        println!(
            "{}",
            serde_json::json!({
                "ready": true,
                "engine": "fognas-daemon-rs",
                "mode": "daemon",
                "host": bound.ip().to_string(),
                "port": bound.port(),
                "token": token,
            })
        );

        let router = build_desktop_daemon_router(runtime, token);
        axum::serve(listener, router).await?;
        cancel.cancel();
    } else {
        let state = Arc::new(SidecarState::new(token.clone()));

        // Emit single-line machine-readable handshake for Electron / Tauri parent process
        println!(
            "{}",
            serde_json::json!({
                "ready": true,
                "engine": "fognas-sidecar-rs",
                "host": bound.ip().to_string(),
                "port": bound.port(),
                "token": token,
            })
        );

        axum::serve(listener, build_sidecar_router(state)).await?;
    }

    Ok(())
}
