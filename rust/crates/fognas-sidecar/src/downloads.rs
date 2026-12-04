//! Native Rust multi-source desktop download engine powered by `fognas-consumer`.
//!
//! Brings the exact same Global Lane Pool + Multi-Armed Bandit + Preemptive Tail Racing +
//! FGMB Auto-Unpack engine from Synology NAS directly into the Windows/macOS/Linux desktop!

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use fognas_consumer::control::ControlClient;
use fognas_consumer::fetcher::HttpRangeChunkFetcher;
use fognas_consumer::runner::{execute_plans_batch, ConsumerRuntimeConfig, PlanExecutionResult};
use fognas_proto::schema::DownloadPlan;
use fognas_scheduler::SchedulerConfig;
use fognas_storage::volume::{PlacementMode, DEFAULT_VOLUME_RESERVE_BYTES};
use serde::{Deserialize, Serialize};
use tokio_util::sync::CancellationToken;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DownloadPollRequest {
    pub control_url: String,
    pub node_id: String,
    pub node_token: String,
    pub output_dir: PathBuf,
    #[serde(default)]
    pub provider_ca_path: Option<PathBuf>,
    #[serde(default = "default_plans")]
    pub max_concurrent_plans: usize,
    #[serde(default = "default_lanes")]
    pub max_global_lanes: usize,
}

fn default_plans() -> usize {
    3
}
fn default_lanes() -> usize {
    12
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DownloadOutcomeSummary {
    pub plan_id: String,
    pub content_hash: String,
    pub file_name: String,
    pub success: bool,
    pub saved_path: Option<String>,
    pub bytes_transferred: u64,
    pub duration_ms: u64,
    pub avg_mbps: f64,
    pub hedges_won: u64,
    pub split_wins: u64,
    pub unpacked_files: Vec<String>,
    pub error: Option<String>,
}

fn result_to_summary(plan: &DownloadPlan, r: PlanExecutionResult) -> DownloadOutcomeSummary {
    let bytes = r.outcome.bytes_transferred;
    let duration_ms = (r.outcome.duration.as_millis() as u64).max(1);
    let avg_mbps = (bytes as f64 * 8.0) / (duration_ms as f64 * 1000.0);
    DownloadOutcomeSummary {
        plan_id: r.plan_id,
        content_hash: plan.content_hash.clone(),
        file_name: plan
            .file_name
            .clone()
            .unwrap_or_else(|| "download.bin".into()),
        success: r.success,
        saved_path: r.landed_path.map(|p| p.to_string_lossy().to_string()),
        bytes_transferred: bytes,
        duration_ms,
        avg_mbps: (avg_mbps * 100.0).round() / 100.0,
        hedges_won: r.outcome.hedged_wins,
        split_wins: r.outcome.split_wins,
        unpacked_files: r
            .unpacked_files
            .into_iter()
            .map(|p| p.to_string_lossy().to_string())
            .collect(),
        error: r.outcome.error,
    }
}

/// Poll control plane for claimable download plans, claim them, and execute concurrently in Rust!
pub async fn poll_and_execute_downloads(
    req: DownloadPollRequest,
    cancel: CancellationToken,
) -> anyhow::Result<Vec<DownloadOutcomeSummary>> {
    std::fs::create_dir_all(&req.output_dir)?;
    let control = Arc::new(ControlClient::new(
        &req.control_url,
        &req.node_token,
        None,
        Duration::from_secs(20),
    )?);
    let worker_id = format!("desktop-rs:{}", std::process::id());
    let pending = control
        .list_claimable_plans(&req.node_id, &worker_id, req.max_concurrent_plans.clamp(1, 8))
        .await?;
    if pending.is_empty() {
        return Ok(Vec::new());
    }

    let mut claimed = Vec::with_capacity(pending.len());
    for p in pending {
        match control.claim_plan(&p.plan_id, &worker_id, 60).await {
            Ok(c) => claimed.push(c),
            Err(err) => {
                tracing::warn!(plan_id = %p.plan_id, error = %err, "failed to claim download plan");
            }
        }
    }
    if claimed.is_empty() {
        return Ok(Vec::new());
    }
    execute_download_plans(req, claimed, cancel).await
}

/// Execute an explicit list of claimed `DownloadPlan`s using `fognas-consumer` (with cancellation support).
pub async fn execute_download_plans(
    req: DownloadPollRequest,
    plans: Vec<DownloadPlan>,
    cancel: CancellationToken,
) -> anyhow::Result<Vec<DownloadOutcomeSummary>> {
    if plans.is_empty() {
        return Ok(Vec::new());
    }
    std::fs::create_dir_all(&req.output_dir)?;
    let control = Arc::new(ControlClient::new(
        &req.control_url,
        &req.node_token,
        None,
        Duration::from_secs(20),
    )?);
    let ca_ref = req.provider_ca_path.as_deref().filter(|p| p.is_file());
    let fetcher = Arc::new(HttpRangeChunkFetcher::new(
        ca_ref,
        Duration::from_secs(12),
        Duration::from_secs(15),
    )?);
    let worker_id = format!("desktop-rs:{}", std::process::id());
    let cfg = ConsumerRuntimeConfig {
        worker_id,
        output_dir: req.output_dir,
        volume_roots: Vec::new(),
        default_volume: None,
        default_account: "FogMaly".into(),
        placement_mode: PlacementMode::Move,
        file_mode: None,
        dir_mode: None,
        owner_ids: None,
        reserve_bytes: DEFAULT_VOLUME_RESERVE_BYTES,
        lease_seconds: 60,
        scheduler_cfg: SchedulerConfig {
            max_global_lanes: req.max_global_lanes.clamp(2, 32),
            ..SchedulerConfig::default()
        },
    };

    let plan_meta: HashMap<String, DownloadPlan> = plans
        .iter()
        .map(|p| (p.plan_id.clone(), p.clone()))
        .collect();

    tokio::select! {
        _ = cancel.cancelled() => {
            Ok(plan_meta
                .into_values()
                .map(|p| DownloadOutcomeSummary {
                    plan_id: p.plan_id,
                    content_hash: p.content_hash,
                    file_name: p.file_name.unwrap_or_else(|| "download.bin".into()),
                    success: false,
                    saved_path: None,
                    bytes_transferred: 0,
                    duration_ms: 0,
                    avg_mbps: 0.0,
                    hedges_won: 0,
                    split_wins: 0,
                    unpacked_files: Vec::new(),
                    error: Some("cancelled by user".into()),
                })
                .collect())
        }
        res = execute_plans_batch(plans, control, fetcher, &cfg) => {
            let results = res?;
            Ok(results
                .into_iter()
                .map(|r| {
                    let plan = plan_meta.get(&r.plan_id).cloned().unwrap_or(DownloadPlan {
                        plan_id: r.plan_id.clone(),
                        request_id: None,
                        consumer_id: String::new(),
                        content_hash: String::new(),
                        file_name: None,
                        target_folder: None,
                        target_volume: None,
                        target_account: None,
                        strategy: None,
                        status: String::new(),
                        claimed_by: None,
                        total_bytes: 0,
                        requested_offset: 0,
                        requested_length: None,
                        parallelism: None,
                        chunk_reassignment: None,
                        selected_providers: None,
                        selected_providers_json: None,
                        chunks: None,
                        chunks_json: None,
                        auth_tokens: None,
                        auth_tokens_json: None,
                    });
                    result_to_summary(&plan, r)
                })
                .collect())
        }
    }
}

pub fn utc_iso_now() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let days = (secs / 86_400) as i64;
    let rem = secs % 86_400;
    let hour = rem / 3600;
    let min = (rem % 3600) / 60;
    let sec = rem % 60;
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
    let y = (yoe as i64) + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = if m <= 2 { y + 1 } else { y };
    format!("{year:04}-{m:02}-{d:02}T{hour:02}:{min:02}:{sec:02}Z")
}

pub fn summary_to_history(s: &DownloadOutcomeSummary) -> crate::store::CompletedTransferRecord {
    crate::store::CompletedTransferRecord {
        plan_id: s.plan_id.clone(),
        request_id: s.plan_id.clone(),
        direction: Some("download".into()),
        target_label: Some("本机".into()),
        source_url: None,
        file_name: s.file_name.clone(),
        saved_path: s.saved_path.clone().unwrap_or_default(),
        content_hash: s.content_hash.clone(),
        actual_hash: s.content_hash.clone(),
        size_bytes: s.bytes_transferred,
        duration_ms: s.duration_ms,
        avg_mbps: s.avg_mbps,
        status: if s.success {
            "completed".into()
        } else if s.error.as_deref() == Some("cancelled by user") {
            "cancelled".into()
        } else {
            "failed".into()
        },
        error_message: s.error.clone(),
        completed_at: utc_iso_now(),
        reassigned_chunks: 0,
        hedges_won: s.hedges_won,
        providers_used: HashMap::new(),
    }
}
