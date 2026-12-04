//! Multi-file Consumer Plan Runner:
//! - Resolves multi-volume Synology placement (volume1/2/3 -> account -> target_folder -> filename)
//! - Executes 1..N claimed plans concurrently inside a single GlobalTransferEngine
//! - Handles live lease/token renewal, batched chunk progress reporting, single-pass verification,
//!   automatic FGMB Micro-Bundle streaming unpack, and control-plane completion reporting.

use std::collections::{HashMap, HashSet};
use std::path::PathBuf;
use std::sync::{Arc, Mutex, RwLock};
use std::time::{Duration, Instant};

use fognas_proto::bundle::is_fgmb_filename;
use fognas_proto::schema::{
    ChunkProgressItem, DownloadPlan, ReportRangeMeta, SchedulerReportMeta, TransferReportMetadata,
    TransferReportPayload,
};
use fognas_scheduler::{
    EngineFileJob, EngineJobOutcome, GlobalTransferEngine, ProviderConfig, SchedulerConfig,
    WorkChunk,
};
use fognas_storage::staging::{
    CompletedChunkMeta, StagingFile, DEFAULT_CHECKPOINT_FLUSH_INTERVAL,
};
use fognas_storage::unpack::{file_is_fgmb_bundle, unpack_fgmb_into_volume};
use fognas_storage::volume::{
    file_into_account_volume, resolve_volume_folder_routing, sanitize_library_filename,
    select_volume_root, PlacementMode, VolumePlacementTarget, CAS_DIRNAME,
    DEFAULT_VOLUME_RESERVE_BYTES,
};
use tokio_util::sync::CancellationToken;

use crate::control::ControlClient;
use crate::fetcher::{HttpRangeChunkFetcher, JobFetchContext};

#[derive(Debug, Clone)]
pub struct ConsumerRuntimeConfig {
    pub worker_id: String,
    pub output_dir: PathBuf,
    pub volume_roots: Vec<(String, PathBuf)>,
    pub default_volume: Option<String>,
    pub default_account: String,
    pub placement_mode: PlacementMode,
    pub file_mode: Option<u32>,
    pub dir_mode: Option<u32>,
    pub owner_ids: Option<(u32, u32)>,
    pub reserve_bytes: u64,
    pub lease_seconds: u64,
    pub scheduler_cfg: SchedulerConfig,
}

impl Default for ConsumerRuntimeConfig {
    fn default() -> Self {
        Self {
            worker_id: format!("fognas-consumer-rs:{}", std::process::id()),
            output_dir: PathBuf::from("./downloads"),
            volume_roots: Vec::new(),
            default_volume: None,
            default_account: "FogMaly".into(),
            placement_mode: PlacementMode::Move,
            file_mode: Some(0o664),
            dir_mode: Some(0o775),
            owner_ids: None,
            reserve_bytes: DEFAULT_VOLUME_RESERVE_BYTES,
            lease_seconds: 60,
            scheduler_cfg: SchedulerConfig::default(),
        }
    }
}

#[derive(Debug, Clone)]
pub struct PlanExecutionResult {
    pub plan_id: String,
    pub success: bool,
    pub landed_path: Option<PathBuf>,
    pub unpacked_files: Vec<PathBuf>,
    pub outcome: EngineJobOutcome,
}

fn resolve_volume_target(
    plan: &DownloadPlan,
    cfg: &ConsumerRuntimeConfig,
) -> Option<VolumePlacementTarget> {
    if cfg.volume_roots.is_empty() {
        return None;
    }
    let vol_names: HashSet<String> = cfg.volume_roots.iter().map(|(n, _)| n.clone()).collect();
    let (pref_vol, account, inner_folder) = resolve_volume_folder_routing(
        plan.target_folder.as_deref(),
        plan.target_volume.as_deref(),
        plan.target_account.as_deref(),
        &vol_names,
        Some(&cfg.default_account),
    )
    .unwrap_or_else(|_| (None, Some(cfg.default_account.clone()), None));

    let account = account?;
    let required = plan.effective_length();
    let (volume_name, volume_root) = select_volume_root(
        &cfg.volume_roots,
        pref_vol.as_deref(),
        cfg.default_volume.as_deref(),
        required,
        cfg.reserve_bytes,
    )?;

    Some(VolumePlacementTarget {
        volume_name,
        volume_root: volume_root.clone(),
        staging_dir: volume_root.join(CAS_DIRNAME),
        account,
        target_folder: inner_folder,
        placement_mode: cfg.placement_mode,
        file_mode: cfg.file_mode,
        dir_mode: cfg.dir_mode,
        owner_ids: cfg.owner_ids,
    })
}

fn make_attempt_id(kind: &str, chunk_id: &str) -> String {
    use std::sync::atomic::{AtomicU64, Ordering};
    static COUNTER: AtomicU64 = AtomicU64::new(1);
    let seq = COUNTER.fetch_add(1, Ordering::Relaxed);
    let clean_chunk: String = chunk_id
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | ':' | '-') {
                c
            } else {
                '-'
            }
        })
        .take(64)
        .collect();
    let mut id = format!("rust-{kind}-{clean_chunk}-{seq:08x}");
    while id.len() < 16 {
        id.push('0');
    }
    id.truncate(128);
    id
}

/// Execute 1..N claimed DownloadPlans concurrently in a single Global Lane Pool!
pub async fn execute_plans_batch(
    plans: Vec<DownloadPlan>,
    control: Arc<ControlClient>,
    fetcher: Arc<HttpRangeChunkFetcher>,
    cfg: &ConsumerRuntimeConfig,
) -> anyhow::Result<Vec<PlanExecutionResult>> {
    if plans.is_empty() {
        return Ok(Vec::new());
    }

    struct PreparedPlan {
        plan: DownloadPlan,
        volume_target: Option<VolumePlacementTarget>,
        staging: Arc<StagingFile>,
        progress_queue: Arc<Mutex<Vec<ChunkProgressItem>>>,
        provider_endpoint_meta: HashMap<String, (usize, String, String)>,
        resumed_providers_used: HashMap<String, String>,
        total_chunks: usize,
        resumed_chunks: usize,
        lease_cancel: CancellationToken,
    }

    let mut prepared = Vec::with_capacity(plans.len());
    let mut engine_jobs = Vec::with_capacity(plans.len());

    for plan in plans {
        let providers = plan.parse_providers()?;
        let chunks = plan.parse_chunks()?;
        let auth_tokens = Arc::new(RwLock::new(plan.parse_auth_tokens()?));

        let mut provider_urls: HashMap<String, Vec<String>> = HashMap::new();
        let mut provider_endpoint_meta: HashMap<String, (usize, String, String)> = HashMap::new();
        let mut provider_cfgs: Vec<ProviderConfig> = Vec::new();
        for p in &providers {
            let mut urls: Vec<String> = p
                .endpoint_candidates
                .iter()
                .filter_map(|c| c.resolved_url().map(ToOwned::to_owned))
                .collect();
            if urls.is_empty() {
                if let Some(ep) = &p.endpoint {
                    urls.push(ep.clone());
                }
            }
            let first_cand = p.endpoint_candidates.first();
            let cand_idx = first_cand.and_then(|c| c.candidate_index).unwrap_or(0);
            let transport_mode = first_cand
                .and_then(|c| c.transport_mode.clone())
                .unwrap_or_else(|| "direct_https".into());
            let path_type = first_cand
                .and_then(|c| c.path_type.clone())
                .unwrap_or_else(|| "advertised".into());
            provider_endpoint_meta.insert(
                p.provider_id.clone(),
                (cand_idx, transport_mode, path_type),
            );
            provider_urls.insert(p.provider_id.clone(), urls);
            provider_cfgs.push(ProviderConfig {
                provider_id: p.provider_id.clone(),
                parallelism_cap: p.effective_parallelism_cap(),
            });
        }

        let volume_target = resolve_volume_target(&plan, cfg);
        let staging_dir = volume_target
            .as_ref()
            .map(|v| v.staging_dir.clone())
            .unwrap_or_else(|| cfg.output_dir.clone());

        let total_bytes = plan.effective_length();
        let staging = Arc::new(StagingFile::open_or_resume(
            &staging_dir,
            &plan.plan_id,
            &plan.content_hash,
            total_bytes,
            DEFAULT_CHECKPOINT_FLUSH_INTERVAL,
        )?);

        // Filter out already-completed chunks from crash checkpoint
        let total_chunks = chunks.len();
        let mut resumed_chunks = 0usize;
        let mut resumed_providers_used: HashMap<String, String> = HashMap::new();
        let mut work_chunks = Vec::with_capacity(chunks.len());
        let progress_queue: Arc<Mutex<Vec<ChunkProgressItem>>> = Arc::new(Mutex::new(Vec::new()));

        for c in chunks {
            if staging.is_chunk_completed(&c.chunk_id) {
                resumed_chunks += 1;
                resumed_providers_used.insert(c.chunk_id.clone(), c.provider_id.clone());
                let attempt_id = make_attempt_id("resumed", &c.chunk_id);
                progress_queue.lock().unwrap().push(ChunkProgressItem {
                    chunk_id: c.chunk_id,
                    worker_id: cfg.worker_id.clone(),
                    bytes_completed: c.length,
                    status: "completed".into(),
                    attempt_scope: "chunk".into(),
                    attempt_id,
                    provider_id: c.provider_id,
                    endpoint_candidate_index: Some(0),
                    resumed: true,
                    error_code: None,
                    error_message: None,
                });
                continue;
            }
            let mut allowed = vec![c.provider_id.clone()];
            for alt in c.alternate_provider_ids {
                if !allowed.contains(&alt) {
                    allowed.push(alt);
                }
            }
            work_chunks.push(WorkChunk {
                chunk_id: c.chunk_id,
                ordinal: c.ordinal,
                offset: c.offset,
                length: c.length,
                primary_provider: c.provider_id,
                allowed_providers: allowed,
                expected_sha256: c.sha256,
                expected_blake3: c.blake3,
            });
        }

        fetcher.register_job(
            plan.plan_id.clone(),
            Arc::new(JobFetchContext {
                plan_id: plan.plan_id.clone(),
                consumer_id: plan.consumer_id.clone(),
                provider_urls,
                auth_tokens: Arc::clone(&auth_tokens),
            }),
        );

        // Background lease renewal + retry-preserving batched progress flush task per active plan
        let lease_cancel = CancellationToken::new();
        let lease_cancel_bg = lease_cancel.clone();
        let ctrl_bg = Arc::clone(&control);
        let tokens_bg = Arc::clone(&auth_tokens);
        let pq_bg = Arc::clone(&progress_queue);
        let plan_id_bg = plan.plan_id.clone();
        let worker_id_bg = cfg.worker_id.clone();
        let lease_secs = cfg.lease_seconds;

        tokio::spawn(async move {
            let mut progress_tick = tokio::time::interval(Duration::from_secs(1));
            let renew_every = Duration::from_secs((lease_secs / 3).clamp(10, 18));
            let mut last_renew = Instant::now();
            loop {
                tokio::select! {
                    _ = lease_cancel_bg.cancelled() => break,
                    _ = progress_tick.tick() => {
                        let batch: Vec<ChunkProgressItem> = {
                            let mut q = pq_bg.lock().unwrap();
                            std::mem::take(&mut *q)
                        };
                        if !batch.is_empty() {
                            if let Err(err) = ctrl_bg.report_chunk_progress_batch(&plan_id_bg, &batch).await {
                                tracing::warn!(
                                    plan_id = %plan_id_bg,
                                    batch_len = batch.len(),
                                    error = %err,
                                    "chunk progress batch failed; requeueing for retry"
                                );
                                requeue_failed_progress(&pq_bg, batch);
                            }
                        }
                        if last_renew.elapsed() >= renew_every {
                            match ctrl_bg.claim_plan(&plan_id_bg, &worker_id_bg, lease_secs).await {
                                Ok(renewed) => {
                                    if let Ok(fresh_tokens) = renewed.parse_auth_tokens() {
                                        *tokens_bg.write().unwrap() = fresh_tokens;
                                    }
                                    last_renew = Instant::now();
                                }
                                Err(err) => {
                                    tracing::warn!(
                                        plan_id = %plan_id_bg,
                                        error = %err,
                                        "plan lease renewal failed; will retry on next tick"
                                    );
                                }
                            }
                        }
                    }
                }
            }
        });

        let staging_cb = Arc::clone(&staging);
        let pq_cb = Arc::clone(&progress_queue);
        let worker_cb = cfg.worker_id.clone();

        let is_fast = total_bytes <= fognas_scheduler::racer::FAST_LANE_MAX_BYTES
            || plan
                .file_name
                .as_deref()
                .is_some_and(is_fgmb_filename);

        engine_jobs.push(EngineFileJob {
            job_id: plan.plan_id.clone(),
            total_bytes,
            is_fast_lane: is_fast,
            providers: provider_cfgs,
            chunks: work_chunks,
            on_commit: Arc::new(move |evt| {
                staging_cb
                    .write_at(evt.offset, &evt.bytes)
                    .map_err(|e| e.to_string())?;
                staging_cb
                    .mark_chunk_completed(
                        &evt.chunk_id,
                        CompletedChunkMeta {
                            offset: evt.offset,
                            length: evt.bytes.len() as u64,
                            provider_id: evt.provider_id.clone(),
                            sha256: None,
                            blake3: None,
                        },
                    )
                    .map_err(|e| e.to_string())?;
                let attempt_id = make_attempt_id(
                    if evt.was_hedged { "hedged" } else { "primary" },
                    &evt.chunk_id,
                );
                pq_cb.lock().unwrap().push(ChunkProgressItem {
                    chunk_id: evt.chunk_id,
                    worker_id: worker_cb.clone(),
                    bytes_completed: evt.bytes.len() as u64,
                    status: "completed".into(),
                    attempt_scope: "chunk".into(),
                    attempt_id,
                    provider_id: evt.provider_id,
                    endpoint_candidate_index: Some(0),
                    resumed: false,
                    error_code: None,
                    error_message: None,
                });
                Ok(())
            }),
        });

        prepared.push(PreparedPlan {
            plan,
            volume_target,
            staging,
            progress_queue,
            provider_endpoint_meta,
            resumed_providers_used,
            total_chunks,
            resumed_chunks,
            lease_cancel,
        });
    }

    let engine = GlobalTransferEngine::new(cfg.scheduler_cfg.clone());
    let outcomes = engine.run_jobs(engine_jobs, Arc::clone(&fetcher)).await;

    let mut results = Vec::with_capacity(prepared.len());
    for (prep, outcome) in prepared.into_iter().zip(outcomes.into_iter()) {
        prep.lease_cancel.cancel();
        fetcher.unregister_job(&prep.plan.plan_id);

        // Flush all remaining/requeued chunk progress with retries BEFORE posting final report,
        // because the real control plane requires every chunk to be recorded `completed` first.
        if let Err(err) =
            flush_progress_with_retry(&control, &prep.plan.plan_id, &prep.progress_queue, 5).await
        {
            tracing::error!(
                plan_id = %prep.plan.plan_id,
                error = %err,
                "failed to flush final chunk progress batch after retries"
            );
        }

        let mut landed_path: Option<PathBuf> = None;
        let mut unpacked_files: Vec<PathBuf> = Vec::new();
        let mut actual_hash: Option<String> = None;
        let mut final_success = outcome.success;
        let mut final_error = outcome.error.clone();

        if outcome.success {
            let staging_owned = Arc::try_unwrap(prep.staging)
                .map_err(|_| anyhow::anyhow!("staging Arc still referenced"))?;
            let expected_hash = prep.plan.content_hash.clone();

            match tokio::task::spawn_blocking(move || {
                staging_owned.verify_and_finalize(&expected_hash)
            })
            .await?
            {
                Ok((verified_path, digest)) => {
                    actual_hash = Some(digest.sha256_prefixed);
                    let is_bundle = file_is_fgmb_bundle(&verified_path).unwrap_or(false);
                    if is_bundle {
                        if let Some(ref vtarget) = prep.volume_target {
                            match unpack_fgmb_into_volume(&verified_path, vtarget, true) {
                                Ok(unpacked) => {
                                    unpacked_files =
                                        unpacked.into_iter().map(|u| u.landed_path).collect();
                                    landed_path = unpacked_files.first().cloned();
                                }
                                Err(err) => {
                                    final_success = false;
                                    final_error = Some(format!("FGMB unpack failed: {err}"));
                                }
                            }
                        } else {
                            landed_path = Some(verified_path);
                        }
                    } else if let Some(ref vtarget) = prep.volume_target {
                        let fallback = prep.plan.content_hash.replace(':', "_");
                        let clean_name = sanitize_library_filename(
                            prep.plan.file_name.as_deref(),
                            &fallback,
                        );
                        match file_into_account_volume(&verified_path, vtarget, &clean_name) {
                            Ok(dest) => landed_path = Some(dest),
                            Err(err) => {
                                final_success = false;
                                final_error = Some(format!("volume placement failed: {err}"));
                            }
                        }
                    } else {
                        landed_path = Some(verified_path);
                    }
                }
                Err(err) => {
                    final_success = false;
                    final_error = Some(err.to_string());
                }
            }
        } else {
            let _ = prep.staging.flush_checkpoint();
        }

        let total_transferred = outcome.bytes_transferred;
        let duration_ms = outcome.duration.as_millis().max(1) as u64;
        let avg_mbps = if final_success {
            ((total_transferred as f64) * 8.0 / (duration_ms as f64 / 1000.0) / 1_000_000.0
                * 100.0)
                .round()
                / 100.0
        } else {
            0.0
        };

        // Merge resumed chunks + newly downloaded chunks so providers_used & endpoints_used
        // cover every chunk in the plan (strictly required by TransferService._verified_success_providers).
        let mut all_providers_used = prep.resumed_providers_used.clone();
        for (chunk_id, prov_id) in &outcome.providers_used {
            all_providers_used.insert(chunk_id.clone(), prov_id.clone());
        }
        let mut endpoints_used: HashMap<String, serde_json::Value> =
            HashMap::with_capacity(all_providers_used.len());
        for (chunk_id, prov_id) in &all_providers_used {
            let (cand_idx, transport_mode, path_type) = prep
                .provider_endpoint_meta
                .get(prov_id)
                .cloned()
                .unwrap_or_else(|| (0, "direct_https".into(), "advertised".into()));
            endpoints_used.insert(
                chunk_id.clone(),
                serde_json::json!({
                    "provider_id": prov_id,
                    "candidate_index": cand_idx,
                    "transport_mode": transport_mode,
                    "path_type": path_type,
                }),
            );
        }

        let meta = TransferReportMetadata {
            output_path: landed_path.as_ref().map(|p| p.to_string_lossy().to_string()),
            library_path: landed_path.as_ref().map(|p| p.to_string_lossy().to_string()),
            content_hash: prep.plan.content_hash.clone(),
            actual_hash,
            full_hash_verified: final_success,
            partial_range: prep.plan.requested_offset > 0
                || prep.plan.effective_length() != prep.plan.total_bytes,
            verification: if final_success {
                "full_hash".into()
            } else {
                "failed".into()
            },
            verified_chunk_count: prep.total_chunks,
            chunk_count: prep.total_chunks,
            resumed_chunk_count: prep.resumed_chunks,
            range: ReportRangeMeta {
                offset: prep.plan.requested_offset,
                length: prep.plan.effective_length(),
                total_bytes: prep.plan.total_bytes,
            },
            providers_used: all_providers_used,
            endpoints_used,
            providers_failed: outcome.providers_failed.clone(),
            scheduler: Some(SchedulerReportMeta {
                engine: "fognas-consumer-rs".into(),
                provider_rates_mbps: outcome.provider_rates_mbps.clone(),
                hedged_wins: outcome.hedged_wins,
                split_wins: outcome.split_wins,
                reassigned_chunks: outcome.reassigned_chunks,
                active_lanes_peak: outcome.active_lanes_peak,
            }),
            unpacked_bundle_files: if unpacked_files.is_empty() {
                None
            } else {
                Some(
                    unpacked_files
                        .iter()
                        .map(|p| p.to_string_lossy().to_string())
                        .collect(),
                )
            },
            error: final_error.clone(),
        };

        let report_payload = TransferReportPayload {
            plan_id: prep.plan.plan_id.clone(),
            participant_id: prep.plan.consumer_id.clone(),
            bytes_transferred: total_transferred,
            duration_ms,
            avg_mbps,
            success: final_success,
            error_code: if final_success {
                None
            } else {
                Some("DownloadError".into())
            },
            metadata_json: serde_json::to_string(&meta)?,
        };
        if let Err(err) =
            post_report_with_retry(&control, &prep.plan.plan_id, &report_payload, 5).await
        {
            tracing::error!(
                plan_id = %prep.plan.plan_id,
                success = final_success,
                error = %err,
                "failed to submit final transfer report to control plane after retries"
            );
        }

        results.push(PlanExecutionResult {
            plan_id: prep.plan.plan_id,
            success: final_success,
            landed_path,
            unpacked_files,
            outcome,
        });
    }

    Ok(results)
}

const MAX_REQUEUED_PROGRESS_ITEMS: usize = 4096;

fn requeue_failed_progress(
    queue: &Arc<Mutex<Vec<ChunkProgressItem>>>,
    mut failed: Vec<ChunkProgressItem>,
) {
    let mut q = queue.lock().unwrap();
    failed.append(&mut *q);
    if failed.len() > MAX_REQUEUED_PROGRESS_ITEMS {
        let excess = failed.len() - MAX_REQUEUED_PROGRESS_ITEMS;
        failed.drain(0..excess);
    }
    *q = failed;
}

async fn flush_progress_with_retry(
    control: &ControlClient,
    plan_id: &str,
    queue: &Arc<Mutex<Vec<ChunkProgressItem>>>,
    max_attempts: usize,
) -> anyhow::Result<()> {
    let mut backoff = Duration::from_millis(250);
    for attempt in 1..=max_attempts.max(1) {
        let batch: Vec<ChunkProgressItem> = {
            let mut q = queue.lock().unwrap();
            std::mem::take(&mut *q)
        };
        if batch.is_empty() {
            return Ok(());
        }
        match control.report_chunk_progress_batch(plan_id, &batch).await {
            Ok(()) => return Ok(()),
            Err(err) => {
                requeue_failed_progress(queue, batch);
                if attempt == max_attempts.max(1) {
                    return Err(err);
                }
                tracing::warn!(
                    plan_id,
                    attempt,
                    error = %err,
                    "retrying final chunk progress flush"
                );
                tokio::time::sleep(backoff).await;
                backoff = (backoff * 2).min(Duration::from_secs(4));
            }
        }
    }
    Ok(())
}

async fn post_report_with_retry(
    control: &ControlClient,
    plan_id: &str,
    payload: &TransferReportPayload,
    max_attempts: usize,
) -> anyhow::Result<()> {
    let mut backoff = Duration::from_millis(300);
    for attempt in 1..=max_attempts.max(1) {
        match control.post_report(plan_id, payload).await {
            Ok(()) => return Ok(()),
            Err(err) => {
                if attempt == max_attempts.max(1) {
                    return Err(err);
                }
                tracing::warn!(
                    plan_id,
                    attempt,
                    error = %err,
                    "retrying transfer report submission"
                );
                tokio::time::sleep(backoff).await;
                backoff = (backoff * 2).min(Duration::from_secs(4));
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::extract::{Path as AxumPath, State};
    use axum::routing::{post, put};
    use axum::{Json, Router};
    use fognas_proto::auth::{issue_transfer_token, TransferTokenParams};
    use fognas_proto::bundle::BundleWriter;
    use fognas_proto::hash::DualHasher;
    use fognas_proto::schema::{
        EndpointCandidate, PlannedChunk, PlannedProvider, ProviderAuthToken, RateAllocation,
    };
    use fognas_provider::catalog::FileCatalog;
    use fognas_provider::relay::CutThroughRelayStore;
    use fognas_provider::server::{build_router, ProviderState};
    use std::time::{SystemTime, UNIX_EPOCH};
    use tokio::sync::Semaphore;

    #[derive(Default)]
    struct MockControlState {
        batch_progress_count: Mutex<usize>,
        reports: Mutex<Vec<TransferReportPayload>>,
    }

    #[tokio::test]
    async fn end_to_end_multi_file_with_regular_file_and_fgmb_auto_unpack() {
        let tmp = tempfile::tempdir().unwrap();
        let prov_dir = tmp.path().join("provider_files");
        let nas_vol3 = tmp.path().join("volume3_fognas");
        std::fs::create_dir_all(&prov_dir).unwrap();
        std::fs::create_dir_all(&nas_vol3).unwrap();

        // 1. Create File A: normal 512 KiB video file
        let movie_bytes: Vec<u8> = (0..(512 * 1024)).map(|i| (i % 251) as u8).collect();
        let movie_digest = DualHasher::hash_bytes(&movie_bytes);
        std::fs::write(prov_dir.join("holiday-4k.mp4"), &movie_bytes).unwrap();

        // 2. Create File B: FGMB v1 Micro-Bundle containing 2 small files
        let mut bundle_wire = Vec::new();
        {
            let mut bw = BundleWriter::new(&mut bundle_wire, 2).unwrap();
            bw.write_entry("notes/todo.txt", 1_700_000_000, b"Buy NAS drives\n".repeat(50).as_slice())
                .unwrap();
            bw.write_entry("pics/cat.jpg", 1_700_000_010, &[0xFF, 0xD8, 0xFF, 0xDB, 9, 8, 7])
                .unwrap();
            bw.finish().unwrap();
        }
        let bundle_digest = DualHasher::hash_bytes(&bundle_wire);
        std::fs::write(prov_dir.join("__fognas_bundle_01.fgmb"), &bundle_wire).unwrap();

        // 3. Start a real fognas-provider server!
        let node_id = "fs-jp-e2e-1";
        let node_token = "e2e-provider-secret";
        let catalog = Arc::new(FileCatalog::new(prov_dir.clone()).unwrap());
        catalog.refresh();
        let prov_state = Arc::new(ProviderState {
            catalog,
            relay: Arc::new(CutThroughRelayStore::new(
                prov_dir.join(".fognas_relay"),
                8 * 1024 * 1024,
            )),
            node_id: Some(node_id.into()),
            node_token: Some(node_token.into()),
            static_token: None,
            allow_unauthenticated: false,
            health_instance: None,
            peer_http: reqwest::Client::new(),
            concurrency_limit: Arc::new(Semaphore::new(32)),
            inventory_notify: None,
        });
        let prov_listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let prov_addr = prov_listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(prov_listener, build_router(prov_state))
                .await
                .unwrap();
        });

        // 4. Start Mock Control Plane supporting progress-batch and reports
        let mock_state = Arc::new(MockControlState::default());
        let cp_router = Router::new()
            .route(
                "/api/transfers/plans/:plan_id/chunks/progress-batch",
                put(
                    |State(st): State<Arc<MockControlState>>,
                     Json(body): Json<fognas_proto::schema::ChunkProgressBatchRequest>| async move {
                        *st.batch_progress_count.lock().unwrap() += body.items.len();
                        Json(serde_json::json!({ "ok": true }))
                    },
                ),
            )
            .route(
                "/api/transfers/plans/:plan_id/reports",
                post(
                    |State(st): State<Arc<MockControlState>>,
                     AxumPath(_plan_id): AxumPath<String>,
                     Json(body): Json<TransferReportPayload>| async move {
                        st.reports.lock().unwrap().push(body);
                        Json(serde_json::json!({ "ok": true }))
                    },
                ),
            )
            .with_state(Arc::clone(&mock_state));
        let cp_listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let cp_addr = cp_listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(cp_listener, cp_router).await.unwrap();
        });

        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_secs() as i64;

        let make_plan = |plan_id: &str,
                         file_name: &str,
                         target_folder: &str,
                         data: &[u8],
                         hash: &str,
                         chunk_size: usize| {
            let tok = issue_transfer_token(
                node_token.as_bytes(),
                &TransferTokenParams {
                    provider_id: node_id,
                    consumer_id: "fs-cn-synology-sa6400",
                    content_hash: hash,
                    plan_id,
                    overlay_provider: "direct_https",
                    provider_peer_id: node_id,
                    consumer_peer_id: "fs-cn-synology-sa6400",
                    now_unix: now,
                    ttl_seconds: 60,
                    range_start: 0,
                    range_length: data.len() as u64,
                },
            )
            .unwrap();
            let mut chunks = Vec::new();
            let mut off = 0usize;
            let mut ord = 0usize;
            while off < data.len() {
                let len = chunk_size.min(data.len() - off);
                let d = DualHasher::hash_bytes(&data[off..off + len]);
                chunks.push(PlannedChunk {
                    chunk_id: format!("{plan_id}_c{ord}"),
                    ordinal: ord,
                    offset: off as u64,
                    length: len as u64,
                    provider_id: node_id.into(),
                    alternate_provider_ids: vec![],
                    sha256: Some(d.sha256_hex),
                    blake3: Some(d.blake3_hex),
                });
                off += len;
                ord += 1;
            }
            let mut tokens = HashMap::new();
            tokens.insert(
                node_id.to_string(),
                ProviderAuthToken {
                    token: tok,
                    expires_at: None,
                },
            );
            DownloadPlan {
                plan_id: plan_id.into(),
                request_id: Some(format!("req_{plan_id}")),
                consumer_id: "fs-cn-synology-sa6400".into(),
                content_hash: hash.into(),
                file_name: Some(file_name.into()),
                target_folder: Some(target_folder.into()),
                target_volume: Some("volume3".into()),
                target_account: Some("FogMaly".into()),
                strategy: Some("multi_provider_range".into()),
                status: "running".into(),
                claimed_by: Some("fognas-consumer-rs:test".into()),
                total_bytes: data.len() as u64,
                requested_offset: 0,
                requested_length: Some(data.len() as u64),
                parallelism: Some(4),
                chunk_reassignment: Some(true),
                selected_providers: Some(vec![PlannedProvider {
                    provider_id: node_id.into(),
                    parallelism_cap: Some(4),
                    rate_allocation: Some(RateAllocation {
                        parallelism_cap: Some(4),
                        target_mbps: None,
                    }),
                    endpoint_candidates: vec![EndpointCandidate {
                        url: Some(format!("http://{prov_addr}/agent/files/{hash}")),
                        endpoint: None,
                        candidate_index: Some(0),
                        transport_mode: Some("https".into()),
                        path_type: Some("direct".into()),
                    }],
                    endpoint: None,
                }]),
                selected_providers_json: None,
                chunks: Some(chunks),
                chunks_json: None,
                auth_tokens: Some(tokens),
                auth_tokens_json: None,
            }
        };

        let plan_movie = make_plan(
            "plan_movie_1",
            "holiday-4k.mp4",
            "影视/2026",
            &movie_bytes,
            &movie_digest.sha256_prefixed,
            256 * 1024,
        );
        let plan_bundle = make_plan(
            "plan_bundle_1",
            "__fognas_bundle_01.fgmb",
            "日常同步",
            &bundle_wire,
            &bundle_digest.sha256_prefixed,
            bundle_wire.len(),
        );

        let control = Arc::new(
            ControlClient::new(&format!("http://{cp_addr}"), "cp-node-tok", None, Duration::from_secs(10))
                .unwrap(),
        );
        let fetcher = Arc::new(
            HttpRangeChunkFetcher::new(None, Duration::from_secs(5), Duration::from_secs(10))
                .unwrap(),
        );
        let cfg = ConsumerRuntimeConfig {
            worker_id: "fognas-consumer-rs:test".into(),
            output_dir: tmp.path().join("fallback"),
            volume_roots: vec![("volume3".into(), nas_vol3.clone())],
            default_volume: Some("volume3".into()),
            default_account: "FogMaly".into(),
            placement_mode: PlacementMode::Move,
            file_mode: Some(0o664),
            dir_mode: Some(0o775),
            owner_ids: None,
            reserve_bytes: 0,
            lease_seconds: 60,
            scheduler_cfg: SchedulerConfig::default(),
        };

        // Run BOTH plans concurrently inside one Global Lane Pool!
        let results = execute_plans_batch(vec![plan_movie, plan_bundle], control, fetcher, &cfg)
            .await
            .unwrap();

        assert_eq!(results.len(), 2);
        assert!(results[0].success);
        assert_eq!(
            results[0].landed_path.as_ref().unwrap(),
            &nas_vol3.join("FogMaly/影视/2026/holiday-4k.mp4")
        );
        assert_eq!(
            std::fs::read(results[0].landed_path.as_ref().unwrap()).unwrap(),
            movie_bytes
        );

        assert!(results[1].success);
        assert_eq!(results[1].unpacked_files.len(), 2);
        assert_eq!(
            std::fs::read(nas_vol3.join("FogMaly/日常同步/notes/todo.txt")).unwrap(),
            b"Buy NAS drives\n".repeat(50)
        );
        assert_eq!(
            std::fs::read(nas_vol3.join("FogMaly/日常同步/pics/cat.jpg")).unwrap(),
            vec![0xFF, 0xD8, 0xFF, 0xDB, 9, 8, 7]
        );

        // Verify both reports reached control plane with full metadata_json!
        let reports = mock_state.reports.lock().unwrap();
        assert_eq!(reports.len(), 2);
        assert!(reports.iter().all(|r| r.success));
        let bundle_meta: serde_json::Value = serde_json::from_str(&reports[1].metadata_json).unwrap();
        assert_eq!(bundle_meta["unpacked_bundle_files"].as_array().unwrap().len(), 2);
        assert_eq!(bundle_meta["scheduler"]["engine"], "fognas-consumer-rs");
        // Verify endpoints_used covers every chunk in providers_used
        let movie_meta: serde_json::Value = serde_json::from_str(&reports[0].metadata_json).unwrap();
        assert_eq!(
            movie_meta["endpoints_used"].as_object().unwrap().len(),
            movie_meta["providers_used"].as_object().unwrap().len()
        );
    }

    #[tokio::test]
    async fn progress_batch_requeues_after_transient_503_and_never_drops_items() {
        use std::sync::atomic::{AtomicUsize, Ordering};

        #[derive(Default)]
        struct FlakyState {
            attempts: AtomicUsize,
            accepted_chunks: Mutex<Vec<String>>,
        }

        let flaky = Arc::new(FlakyState::default());
        let app = Router::new()
            .route(
                "/api/transfers/plans/:plan_id/chunks/progress-batch",
                put(
                    |State(st): State<Arc<FlakyState>>,
                     Json(body): Json<fognas_proto::schema::ChunkProgressBatchRequest>| async move {
                        let n = st.attempts.fetch_add(1, Ordering::SeqCst) + 1;
                        if n <= 2 {
                            return (
                                axum::http::StatusCode::SERVICE_UNAVAILABLE,
                                Json(serde_json::json!({ "detail": "transient link drop" })),
                            );
                        }
                        let mut acc = st.accepted_chunks.lock().unwrap();
                        for it in body.items {
                            acc.push(it.chunk_id);
                        }
                        (axum::http::StatusCode::OK, Json(serde_json::json!({ "ok": true })))
                    },
                ),
            )
            .with_state(Arc::clone(&flaky));

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(listener, app).await.unwrap();
        });

        let control =
            ControlClient::new(&format!("http://{addr}"), "tok", None, Duration::from_secs(5))
                .unwrap();
        let queue = Arc::new(Mutex::new(vec![
            ChunkProgressItem {
                chunk_id: "c0".into(),
                worker_id: "w1".into(),
                bytes_completed: 1024,
                status: "completed".into(),
                attempt_scope: "chunk".into(),
                attempt_id: "primary".into(),
                provider_id: "p1".into(),
                endpoint_candidate_index: Some(0),
                resumed: false,
                error_code: None,
                error_message: None,
            },
            ChunkProgressItem {
                chunk_id: "c1".into(),
                worker_id: "w1".into(),
                bytes_completed: 1024,
                status: "completed".into(),
                attempt_scope: "chunk".into(),
                attempt_id: "primary".into(),
                provider_id: "p1".into(),
                endpoint_candidate_index: Some(0),
                resumed: false,
                error_code: None,
                error_message: None,
            },
        ]));

        flush_progress_with_retry(&control, "plan_flaky", &queue, 5)
            .await
            .unwrap();
        assert_eq!(flaky.attempts.load(Ordering::SeqCst), 3);
        assert_eq!(
            *flaky.accepted_chunks.lock().unwrap(),
            vec!["c0".to_string(), "c1".to_string()]
        );
        assert!(queue.lock().unwrap().is_empty());
    }

    #[tokio::test]
    async fn resumed_plan_includes_resumed_chunks_in_providers_used_endpoints_used_and_bytes() {
        let tmp = tempfile::tempdir().unwrap();
        let prov_dir = tmp.path().join("prov");
        let out_dir = tmp.path().join("out");
        std::fs::create_dir_all(&prov_dir).unwrap();
        std::fs::create_dir_all(&out_dir).unwrap();

        let data: Vec<u8> = (0..(256 * 1024)).map(|i| ((i * 7) % 251) as u8).collect();
        let digest = DualHasher::hash_bytes(&data);
        std::fs::write(prov_dir.join("resume.bin"), &data).unwrap();

        let node_id = "fs-resume-1";
        let node_token = "resume-secret-token";
        let catalog = Arc::new(FileCatalog::new(prov_dir.clone()).unwrap());
        catalog.refresh();
        let prov_state = Arc::new(ProviderState {
            catalog,
            relay: Arc::new(CutThroughRelayStore::new(
                prov_dir.join(".fognas_relay"),
                4 * 1024 * 1024,
            )),
            node_id: Some(node_id.into()),
            node_token: Some(node_token.into()),
            static_token: None,
            allow_unauthenticated: false,
            health_instance: None,
            peer_http: reqwest::Client::new(),
            concurrency_limit: Arc::new(Semaphore::new(16)),
            inventory_notify: None,
        });
        let prov_listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let prov_addr = prov_listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(prov_listener, build_router(prov_state))
                .await
                .unwrap();
        });

        let mock_state = Arc::new(MockControlState::default());
        let cp_router = Router::new()
            .route(
                "/api/transfers/plans/:plan_id/chunks/progress-batch",
                put(
                    |State(st): State<Arc<MockControlState>>,
                     Json(body): Json<fognas_proto::schema::ChunkProgressBatchRequest>| async move {
                        *st.batch_progress_count.lock().unwrap() += body.items.len();
                        Json(serde_json::json!({ "ok": true }))
                    },
                ),
            )
            .route(
                "/api/transfers/plans/:plan_id/reports",
                post(
                    |State(st): State<Arc<MockControlState>>,
                     AxumPath(_plan_id): AxumPath<String>,
                     Json(body): Json<TransferReportPayload>| async move {
                        st.reports.lock().unwrap().push(body);
                        Json(serde_json::json!({ "ok": true }))
                    },
                ),
            )
            .with_state(Arc::clone(&mock_state));
        let cp_listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let cp_addr = cp_listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(cp_listener, cp_router).await.unwrap();
        });

        // Pre-seed chunk 0 (first 128 KiB) into staging checkpoint to simulate crash recovery
        let half = 128 * 1024usize;
        {
            let pre = StagingFile::open_or_resume(
                &out_dir,
                "plan_resume_1",
                &digest.sha256_prefixed,
                data.len() as u64,
                DEFAULT_CHECKPOINT_FLUSH_INTERVAL,
            )
            .unwrap();
            pre.write_at(0, &data[..half]).unwrap();
            pre.mark_chunk_completed(
                "plan_resume_1_c0",
                CompletedChunkMeta {
                    offset: 0,
                    length: half as u64,
                    provider_id: node_id.into(),
                    sha256: None,
                    blake3: None,
                },
            )
            .unwrap();
            pre.flush_checkpoint().unwrap();
        }

        let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_secs() as i64;
        let tok = issue_transfer_token(
            node_token.as_bytes(),
            &TransferTokenParams {
                provider_id: node_id,
                consumer_id: "fs-cn-synology-sa6400",
                content_hash: &digest.sha256_prefixed,
                plan_id: "plan_resume_1",
                overlay_provider: "direct_https",
                provider_peer_id: node_id,
                consumer_peer_id: "fs-cn-synology-sa6400",
                now_unix: now,
                ttl_seconds: 60,
                range_start: 0,
                range_length: data.len() as u64,
            },
        )
        .unwrap();
        let mut tokens = HashMap::new();
        tokens.insert(
            node_id.to_string(),
            ProviderAuthToken {
                token: tok,
                expires_at: None,
            },
        );
        let plan = DownloadPlan {
            plan_id: "plan_resume_1".into(),
            request_id: Some("req_resume_1".into()),
            consumer_id: "fs-cn-synology-sa6400".into(),
            content_hash: digest.sha256_prefixed.clone(),
            file_name: Some("resume.bin".into()),
            target_folder: None,
            target_volume: None,
            target_account: None,
            strategy: Some("single_provider".into()),
            status: "running".into(),
            claimed_by: Some("w-resume".into()),
            total_bytes: data.len() as u64,
            requested_offset: 0,
            requested_length: Some(data.len() as u64),
            parallelism: Some(2),
            chunk_reassignment: Some(true),
            selected_providers: Some(vec![PlannedProvider {
                provider_id: node_id.into(),
                parallelism_cap: Some(2),
                rate_allocation: None,
                endpoint_candidates: vec![EndpointCandidate {
                    url: Some(format!("http://{prov_addr}/agent/files/{}", digest.sha256_prefixed)),
                    endpoint: None,
                    candidate_index: Some(0),
                    transport_mode: Some("direct_https".into()),
                    path_type: Some("advertised".into()),
                }],
                endpoint: None,
            }]),
            selected_providers_json: None,
            chunks: Some(vec![
                PlannedChunk {
                    chunk_id: "plan_resume_1_c0".into(),
                    ordinal: 0,
                    offset: 0,
                    length: half as u64,
                    provider_id: node_id.into(),
                    alternate_provider_ids: vec![],
                    sha256: Some(DualHasher::hash_bytes(&data[..half]).sha256_hex),
                    blake3: None,
                },
                PlannedChunk {
                    chunk_id: "plan_resume_1_c1".into(),
                    ordinal: 1,
                    offset: half as u64,
                    length: half as u64,
                    provider_id: node_id.into(),
                    alternate_provider_ids: vec![],
                    sha256: Some(DualHasher::hash_bytes(&data[half..]).sha256_hex),
                    blake3: None,
                },
            ]),
            chunks_json: None,
            auth_tokens: Some(tokens),
            auth_tokens_json: None,
        };

        let control = Arc::new(
            ControlClient::new(&format!("http://{cp_addr}"), "cp-tok", None, Duration::from_secs(10))
                .unwrap(),
        );
        let fetcher = Arc::new(
            HttpRangeChunkFetcher::new(None, Duration::from_secs(5), Duration::from_secs(10))
                .unwrap(),
        );
        let cfg = ConsumerRuntimeConfig {
            worker_id: "w-resume".into(),
            output_dir: out_dir,
            ..ConsumerRuntimeConfig::default()
        };

        let res = execute_plans_batch(vec![plan], control, fetcher, &cfg)
            .await
            .unwrap();
        assert!(res[0].success);

        let reports = mock_state.reports.lock().unwrap();
        assert_eq!(reports.len(), 1);
        assert_eq!(reports[0].bytes_transferred, data.len() as u64);
        let meta: serde_json::Value = serde_json::from_str(&reports[0].metadata_json).unwrap();
        assert_eq!(meta["resumed_chunk_count"], 1);
        let pu = meta["providers_used"].as_object().unwrap();
        let eu = meta["endpoints_used"].as_object().unwrap();
        assert_eq!(pu.len(), 2);
        assert_eq!(eu.len(), 2);
        assert_eq!(pu["plan_resume_1_c0"], node_id);
        assert_eq!(pu["plan_resume_1_c1"], node_id);
        assert_eq!(eu["plan_resume_1_c0"]["candidate_index"], 0);
        assert_eq!(eu["plan_resume_1_c1"]["transport_mode"], "direct_https");
    }
}
