//! CLI entrypoint for `fognas-agent` (single-binary Rust replacement for `agent/vpsagg_agent.py`).

use std::path::PathBuf;

use clap::Parser;
use tokio_util::sync::CancellationToken;

use fognas_agent::client::NodeAgent;
use fognas_agent::config::{AgentConfig, DEFAULT_CONFIG_PATH};
use fognas_agent::metrics::collect_inventory;
use fognas_agent::AGENT_VERSION;

#[derive(Debug, Parser)]
#[command(
    name = "fognas-agent",
    version = AGENT_VERSION,
    about = "FogNAS single-binary Rust Node Agent (telemetry, enrollment, multi-volume capabilities)"
)]
struct Args {
    #[arg(long, env = "VPSAGG_CONFIG", default_value = DEFAULT_CONFIG_PATH)]
    config: PathBuf,

    /// Send one heartbeat + capability sync and exit.
    #[arg(long)]
    once: bool,

    /// Print non-secret local inventory JSON and exit.
    #[arg(long)]
    print_inventory: bool,

    /// Report installer outcome ("success" or "failed") to /api/nodes/install-result and exit.
    #[arg(long)]
    report_install_result: Option<String>,

    #[arg(long, default_value = "")]
    scheduler: String,

    #[arg(long, default_value = "")]
    install_message: String,
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "fognas_agent=info".into()),
        )
        .init();

    let _ = rustls::crypto::ring::default_provider().install_default();

    let args = Args::parse();
    let config = AgentConfig::load(Some(&args.config))?;

    if args.print_inventory {
        let (heartbeat, inventory) = collect_inventory(&config);
        let out = serde_json::json!({
            "heartbeat": heartbeat,
            "inventory": inventory,
        });
        println!("{}", serde_json::to_string_pretty(&out)?);
        return Ok(());
    }

    let mut agent = NodeAgent::new(config)?;

    if let Some(status) = args.report_install_result.as_deref() {
        if status != "success" && status != "failed" {
            anyhow::bail!("--report-install-result must be 'success' or 'failed'");
        }
        agent
            .report_install_result(status, &args.scheduler, &args.install_message)
            .await?;
        tracing::info!(status, scheduler = %args.scheduler, "install result reported");
        return Ok(());
    }

    if args.once {
        let resp = agent.run_once(true).await?;
        tracing::info!(
            node_id = %resp.get("node_id").and_then(|v| v.as_str()).unwrap_or(""),
            status = %resp.get("status").and_then(|v| v.as_str()).unwrap_or("active"),
            "heartbeat accepted"
        );
        return Ok(());
    }

    let cancel = CancellationToken::new();
    let cancel_sig = cancel.clone();
    tokio::spawn(async move {
        let _ = tokio::signal::ctrl_c().await;
        tracing::info!("shutdown signal received");
        cancel_sig.cancel();
    });

    agent.run_forever(cancel).await;
    Ok(())
}
