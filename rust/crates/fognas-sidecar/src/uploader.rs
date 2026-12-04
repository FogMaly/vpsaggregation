//! Multi-file concurrent uploader with automatic FGMB v1 small-file Micro-Bundle packing.

use std::collections::HashMap;
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use fognas_proto::bundle::{
    plan_micro_bundles, BundleCandidate, BundleWriter, DEFAULT_SMALL_FILE_THRESHOLD,
    DEFAULT_TARGET_BUNDLE_BYTES,
};
use fognas_proto::hash::{adaptive_micro_chunk_size, DualHasher};
use fognas_consumer::control::ControlClient;
use fognas_consumer::relay_v2_send::{push_relay_v2_file_shared, PushProgress, RelayV2SendPool};

/// Process-wide shared uplink lane pool so multiple concurrent file uploads (whether inside one
/// batch or across concurrent `/api/v1/uploads/batch` rolling-window requests) share ONE cap
/// sized to this PC's uplink rather than multiplying streams.
fn global_upload_pool() -> Arc<RelayV2SendPool> {
    static POOL: OnceLock<Arc<RelayV2SendPool>> = OnceLock::new();
    Arc::clone(POOL.get_or_init(|| {
        let lanes = std::env::var("FOGNAS_MAX_UPLOAD_LANES")
            .ok()
            .and_then(|v| v.trim().parse::<usize>().ok())
            .filter(|&v| v > 0)
            .unwrap_or(16);
        RelayV2SendPool::new(lanes)
    }))
}
use fognas_proto::schema::RelayV2InitResponse;
use percent_encoding::{utf8_percent_encode, NON_ALPHANUMERIC};
use reqwest::{Certificate, Client};
use serde::{Deserialize, Serialize};
use tokio::sync::Semaphore;
use tokio_util::sync::CancellationToken;

use crate::events::EventBus;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UploadFileSpec {
    pub local_path: PathBuf,
    pub rel_path: String,
    #[serde(default)]
    pub target_folder: Option<String>,
    #[serde(default)]
    pub target_volume: Option<String>,
    #[serde(default)]
    pub target_account: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UploadBatchRequest {
    pub control_url: String,
    pub node_token: String,
    pub target_node_id: String,
    #[serde(default)]
    pub provider_ca_path: Option<PathBuf>,
    /// Enabled by default now that NAS volume roots unpack FGMB micro-bundles natively.
    #[serde(default = "default_enable_micro_bundles")]
    pub enable_micro_bundles: bool,
    #[serde(default = "default_small_threshold")]
    pub small_file_threshold_bytes: u64,
    #[serde(default = "default_target_bundle")]
    pub target_bundle_bytes: u64,
    #[serde(default = "default_max_concurrent_uploads")]
    pub max_concurrent_uploads: usize,
    #[serde(default = "default_chunk_concurrency")]
    pub chunk_concurrency_per_file: usize,
    pub files: Vec<UploadFileSpec>,
}

fn default_enable_micro_bundles() -> bool {
    true
}
fn default_small_threshold() -> u64 {
    DEFAULT_SMALL_FILE_THRESHOLD
}
fn default_target_bundle() -> u64 {
    DEFAULT_TARGET_BUNDLE_BYTES
}
fn default_max_concurrent_uploads() -> usize {
    2
}
fn default_chunk_concurrency() -> usize {
    16
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UploadTaskSnapshot {
    pub task_id: String,
    pub display_name: String,
    pub is_micro_bundle: bool,
    pub bundled_file_count: usize,
    pub status: String,
    pub total_bytes: u64,
    pub done_bytes: u64,
    pub speed_mbps: f64,
    pub mode: Option<String>,
    pub content_hash: Option<String>,
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BundlePlanPreview {
    pub bundle_count: usize,
    pub bundled_file_count: usize,
    pub standalone_file_count: usize,
    pub bundles: Vec<BundlePreviewGroup>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BundlePreviewGroup {
    pub file_count: usize,
    pub total_raw_bytes: u64,
    pub target_volume: Option<String>,
    pub target_account: Option<String>,
    pub sample_paths: Vec<String>,
}

/// Preview how an upload batch will be partitioned into FGMB Micro-Bundles vs standalone files.
pub fn preview_bundle_plan(
    files: &[UploadFileSpec],
    small_file_threshold: u64,
    target_bundle_bytes: u64,
) -> anyhow::Result<BundlePlanPreview> {
    let mut candidates = Vec::with_capacity(files.len());
    for (idx, f) in files.iter().enumerate() {
        let meta = fs::metadata(&f.local_path)?;
        candidates.push(BundleCandidate {
            id: idx.to_string(),
            rel_path: f.rel_path.clone(),
            size_bytes: meta.len(),
            target_volume: f.target_volume.clone(),
            target_account: f.target_account.clone(),
        });
    }
    let part = plan_micro_bundles(&candidates, small_file_threshold, target_bundle_bytes);
    let bundled_file_count = part.bundles.iter().map(|b| b.entries.len()).sum();
    let bundles: Vec<BundlePreviewGroup> = part
        .bundles
        .into_iter()
        .map(|b| BundlePreviewGroup {
            file_count: b.entries.len(),
            total_raw_bytes: b.total_bytes,
            target_volume: b.target_volume,
            target_account: b.target_account,
            sample_paths: b
                .entries
                .iter()
                .take(5)
                .map(|e| e.rel_path.clone())
                .collect(),
        })
        .collect();
    Ok(BundlePlanPreview {
        bundle_count: bundles.len(),
        bundled_file_count,
        standalone_file_count: part.standalone.len(),
        bundles,
    })
}

fn build_http_client(ca_path: Option<&Path>) -> anyhow::Result<Client> {
    let mut builder = Client::builder()
        .user_agent("FogNAS-Rust-Sidecar/0.1.0")
        .connect_timeout(Duration::from_secs(15))
        .timeout(Duration::from_secs(600))
        .pool_max_idle_per_host(64)
        .tcp_nodelay(true);
    if !fognas_proto::use_system_proxy() {
        builder = builder.no_proxy();
    }
    if let Some(ca) = ca_path {
        if ca.is_file() {
            let pem = fs::read(ca)?;
            for cert in Certificate::from_pem_bundle(&pem)? {
                builder = builder.add_root_certificate(cert);
            }
        }
    }
    Ok(builder.build()?)
}

fn api_base(control_url: &str) -> String {
    let trimmed = control_url.trim().trim_end_matches('/');
    if trimmed.ends_with("/api") {
        trimmed.to_string()
    } else {
        format!("{trimmed}/api")
    }
}

struct PreparedUploadJob {
    task_id: String,
    file_path: PathBuf,
    cleanup_temp_file: bool,
    display_name: String,
    upload_file_name: String,
    target_folder: Option<String>,
    is_micro_bundle: bool,
    bundled_file_count: usize,
    size_bytes: u64,
    content_hash: String,
    blake3_hash: Option<String>,
}

/// Execute an upload batch concurrently (packing small files into FGMB v1 Micro-Bundles first).
pub async fn execute_upload_batch(
    req: UploadBatchRequest,
    task_store: Arc<Mutex<HashMap<String, UploadTaskSnapshot>>>,
) -> anyhow::Result<Vec<UploadTaskSnapshot>> {
    execute_upload_batch_with_hooks(req, task_store, None, None).await
}

/// Execute an upload batch with per-task cancellation tokens and live SSE/UI event broadcasts.
pub async fn execute_upload_batch_with_hooks(
    req: UploadBatchRequest,
    task_store: Arc<Mutex<HashMap<String, UploadTaskSnapshot>>>,
    cancel_tokens: Option<Arc<Mutex<HashMap<String, CancellationToken>>>>,
    events: Option<EventBus>,
) -> anyhow::Result<Vec<UploadTaskSnapshot>> {
    let http = Arc::new(build_http_client(req.provider_ca_path.as_deref())?);
    let base = api_base(&req.control_url);

    // 1. Partition into Micro-Bundles vs standalone files
    let mut file_map: HashMap<String, UploadFileSpec> = HashMap::new();
    let mut candidates = Vec::with_capacity(req.files.len());
    for (idx, spec) in req.files.iter().enumerate() {
        let meta = fs::metadata(&spec.local_path)?;
        let id = idx.to_string();
        file_map.insert(id.clone(), spec.clone());
        candidates.push(BundleCandidate {
            id,
            rel_path: spec.rel_path.clone(),
            size_bytes: meta.len(),
            target_volume: spec.target_volume.clone(),
            target_account: spec.target_account.clone(),
        });
    }

    let (bundles, standalone) = if req.enable_micro_bundles {
        let part = plan_micro_bundles(
            &candidates,
            req.small_file_threshold_bytes,
            req.target_bundle_bytes,
        );
        (part.bundles, part.standalone)
    } else {
        (Vec::new(), candidates)
    };

    let mut jobs: Vec<PreparedUploadJob> = Vec::new();
    let now_ms = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0);

    // 2. Pack each Micro-Bundle into a temporary `.fgmb` file on disk (streaming, bounded RAM)
    let tmp_dir = std::env::temp_dir().join("fognas-sidecar-bundles");
    fs::create_dir_all(&tmp_dir)?;

    for (b_idx, bundle) in bundles.into_iter().enumerate() {
        let task_id = format!("bundle_{now_ms}_{b_idx}");
        let bundle_file_name = format!("__fognas_bundle_{now_ms}_{b_idx}.fgmb");
        let bundle_path = tmp_dir.join(&bundle_file_name);
        let entry_count = bundle.entries.len();

        // Derive bundle target_folder preserving both explicit volume/account and shared folder prefix
        let mut inferred_bases: Vec<Option<String>> = Vec::with_capacity(bundle.entries.len());
        for entry in &bundle.entries {
            let base = file_map.get(&entry.id).and_then(|spec| {
                let tf = spec.target_folder.as_deref()?.trim().trim_matches('/');
                if tf.is_empty() {
                    return None;
                }
                let rel_norm = entry.rel_path.replace('\\', "/");
                if let Some((rel_dir, _)) = rel_norm.rsplit_once('/') {
                    let rel_dir = rel_dir.trim_matches('/');
                    if !rel_dir.is_empty() {
                        if tf == rel_dir {
                            return None;
                        }
                        let suffix = format!("/{rel_dir}");
                        if let Some(prefix) = tf.strip_suffix(&suffix) {
                            let clean = prefix.trim_matches('/');
                            return if clean.is_empty() {
                                None
                            } else {
                                Some(clean.to_string())
                            };
                        }
                    }
                }
                Some(tf.to_string())
            });
            inferred_bases.push(base);
        }
        let shared_base = inferred_bases.first().cloned().flatten().filter(|first| {
            inferred_bases.iter().all(|b| b.as_deref() == Some(first.as_str()))
        });
        let target_folder = match (&bundle.target_volume, &bundle.target_account, shared_base) {
            (Some(v), Some(a), Some(base)) => {
                let prefix = format!("{v}/{a}");
                if base == prefix || base.starts_with(&format!("{prefix}/")) {
                    Some(base)
                } else {
                    Some(format!("{prefix}/{base}"))
                }
            }
            (Some(v), Some(a), None) => Some(format!("{v}/{a}")),
            (Some(v), None, Some(base)) => {
                if base == *v || base.starts_with(&format!("{v}/")) {
                    Some(base)
                } else {
                    Some(format!("{v}/{base}"))
                }
            }
            (Some(v), None, None) => Some(v.clone()),
            (None, _, base) => base,
        };

        // Pack synchronously in blocking pool
        let pack_specs: Vec<(String, PathBuf)> = bundle
            .entries
            .iter()
            .filter_map(|e| {
                file_map
                    .get(&e.id)
                    .map(|s| (e.rel_path.clone(), s.local_path.clone()))
            })
            .collect();
        let bp_clone = bundle_path.clone();
        let summary = tokio::task::spawn_blocking(move || -> anyhow::Result<_> {
            let f = File::create(&bp_clone)?;
            let mut writer = BundleWriter::new(f, pack_specs.len() as u32)?;
            for (rel, lpath) in pack_specs {
                let raw = fs::read(&lpath)?;
                let mtime = fs::metadata(&lpath)
                    .ok()
                    .and_then(|m| m.modified().ok())
                    .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                    .map(|d| d.as_secs() as i64)
                    .unwrap_or(0);
                writer.write_entry(&rel, mtime, &raw)?;
            }
            let (_, summary) = writer.finish()?;
            Ok(summary)
        })
        .await??;

        jobs.push(PreparedUploadJob {
            task_id,
            file_path: bundle_path,
            cleanup_temp_file: true,
            display_name: format!("微包裹 ({entry_count} 个小文件)"),
            upload_file_name: bundle_file_name,
            target_folder,
            is_micro_bundle: true,
            bundled_file_count: entry_count,
            size_bytes: summary.total_wire_bytes,
            content_hash: summary.bundle_sha256_prefixed,
            blake3_hash: None,
        });
    }

    // 3. Prepare standalone files (single-pass DualHasher)
    for (s_idx, cand) in standalone.into_iter().enumerate() {
        let Some(spec) = file_map.get(&cand.id) else {
            continue;
        };
        let lpath = spec.local_path.clone();
        let digest = tokio::task::spawn_blocking(move || -> anyhow::Result<_> {
            let mut f = File::open(&lpath)?;
            let mut hasher = DualHasher::new();
            let mut buf = vec![0u8; 512 * 1024];
            loop {
                let n = f.read(&mut buf)?;
                if n == 0 {
                    break;
                }
                hasher.update(&buf[..n]);
            }
            Ok(hasher.finalize())
        })
        .await??;

        let upload_name = spec
            .local_path
            .file_name()
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_else(|| "upload.bin".into());
        let task_id = format!("upl_{now_ms}_{s_idx}");

        jobs.push(PreparedUploadJob {
            task_id,
            file_path: spec.local_path.clone(),
            cleanup_temp_file: false,
            display_name: upload_name.clone(),
            upload_file_name: upload_name,
            target_folder: spec.target_folder.clone(),
            is_micro_bundle: false,
            bundled_file_count: 1,
            size_bytes: digest.total_bytes,
            content_hash: digest.sha256_prefixed,
            blake3_hash: Some(digest.blake3_hex),
        });
    }

    // Sort shortest / Micro-Bundles first (SRPT!) so small items complete instantly
    jobs.sort_by_key(|j| (!j.is_micro_bundle, j.size_bytes));

    // Register initial task snapshots & cancellation tokens
    for job in &jobs {
        let initial = UploadTaskSnapshot {
            task_id: job.task_id.clone(),
            display_name: job.display_name.clone(),
            is_micro_bundle: job.is_micro_bundle,
            bundled_file_count: job.bundled_file_count,
            status: "queued".into(),
            total_bytes: job.size_bytes,
            done_bytes: 0,
            speed_mbps: 0.0,
            mode: None,
            content_hash: Some(job.content_hash.clone()),
            error: None,
        };
        task_store
            .lock()
            .unwrap()
            .insert(job.task_id.clone(), initial.clone());
        if let Some(ref cmap) = cancel_tokens {
            cmap.lock()
                .unwrap()
                .insert(job.task_id.clone(), CancellationToken::new());
        }
        if let Some(ref bus) = events {
            bus.emit("upload_task", serde_json::to_value(&initial).unwrap_or_default());
        }
    }

    // 4. Upload all jobs concurrently (`max_concurrent_uploads == 0` means unlimited!)
    let sem = if req.max_concurrent_uploads == 0 {
        None
    } else {
        Some(Arc::new(Semaphore::new(req.max_concurrent_uploads)))
    };
    let mut handles = Vec::with_capacity(jobs.len());

    for job in jobs {
        let permit = match &sem {
            Some(s) => Some(s.clone().acquire_owned().await?),
            None => None,
        };
        let http = Arc::clone(&http);
        let base = base.clone();
        let node_token = req.node_token.clone();
        let target_node_id = req.target_node_id.clone();
        let chunk_conc = req.chunk_concurrency_per_file;
        let store = Arc::clone(&task_store);
        let cancel_map = cancel_tokens.clone();
        let job_cancel = cancel_map
            .as_ref()
            .and_then(|m| m.lock().unwrap().get(&job.task_id).cloned())
            .unwrap_or_default();
        let bus = events.clone();

        handles.push(tokio::spawn(async move {
            let _permit = permit;
            let res = tokio::select! {
                _ = job_cancel.cancelled() => Err(anyhow::anyhow!("cancelled")),
                r = upload_single_job(
                    &job,
                    &http,
                    &base,
                    &node_token,
                    &target_node_id,
                    chunk_conc,
                    &store,
                ) => r,
            };

            if job.cleanup_temp_file {
                let _ = fs::remove_file(&job.file_path);
            }
            if let Some(ref cmap) = cancel_map {
                cmap.lock().unwrap().remove(&job.task_id);
            }

            let updated_snap = {
                let mut guard = store.lock().unwrap();
                if let Some(snap) = guard.get_mut(&job.task_id) {
                    match res {
                        Ok(mode) => {
                            snap.status = "completed".into();
                            snap.done_bytes = job.size_bytes;
                            snap.mode = Some(mode);
                        }
                        Err(err) if job_cancel.is_cancelled() || err.to_string() == "cancelled" => {
                            snap.status = "cancelled".into();
                            snap.error = Some("cancelled by user".into());
                        }
                        Err(err) => {
                            snap.status = "failed".into();
                            snap.error = Some(err.to_string());
                        }
                    }
                    Some(snap.clone())
                } else {
                    None
                }
            };
            if let (Some(ref ev), Some(ref snap)) = (bus, &updated_snap) {
                ev.emit("upload_task", serde_json::to_value(snap).unwrap_or_default());
            }
            updated_snap.unwrap()
        }));
    }

    let mut out = Vec::with_capacity(handles.len());
    for h in handles {
        out.push(h.await?);
    }
    Ok(out)
}

#[allow(clippy::too_many_arguments)]
async fn upload_single_job(
    job: &PreparedUploadJob,
    http: &Arc<Client>,
    api_base: &str,
    node_token: &str,
    target_node_id: &str,
    chunk_concurrency: usize,
    store: &Arc<Mutex<HashMap<String, UploadTaskSnapshot>>>,
) -> anyhow::Result<String> {
    {
        if let Some(s) = store.lock().unwrap().get_mut(&job.task_id) {
            s.status = "uploading".into();
        }
    }

    // relay-v2 is the only upload path: the v1 provider staging + download-plan upload is
    // retired, so a refused init is reported as a failure instead of silently falling back.
    // A whole-file retry opens a fresh session, which covers sessions lost to a control-plane
    // restart, a provider dying mid-push or a failed NAS landing.
    let mut attempt = 1u32;
    loop {
        let res = upload_relay_v2(
            job,
            http,
            api_base,
            node_token,
            target_node_id,
            adaptive_micro_chunk_size(job.size_bytes),
            chunk_concurrency,
            store,
        )
        .await;
        let err = match res {
            Ok(mode) => return Ok(mode),
            Err(err) => err,
        };
        let Some(wait) = whole_file_retry_delay(attempt, &err) else {
            return Err(err);
        };
        tracing::warn!(task_id = %job.task_id, attempt, error = %err, "relay-v2 upload failed; retrying the whole file");
        if let Some(s) = store.lock().unwrap().get_mut(&job.task_id) {
            s.status = "uploading".into();
            s.done_bytes = 0;
            s.speed_mbps = 0.0;
        }
        tokio::time::sleep(wait).await;
        attempt += 1;
    }
}

const WHOLE_FILE_RETRY_DELAYS: [Duration; 2] = [Duration::from_secs(5), Duration::from_secs(15)];

/// The control plane refused the upload for a reason a retry cannot change.
#[derive(Debug)]
struct PermanentUploadError(String);

impl std::fmt::Display for PermanentUploadError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for PermanentUploadError {}

/// How long to wait before attempt `attempt + 1`, or `None` when the failure is final.
fn whole_file_retry_delay(attempt: u32, err: &anyhow::Error) -> Option<Duration> {
    if err.downcast_ref::<PermanentUploadError>().is_some() || err.to_string() == "cancelled" {
        return None;
    }
    WHOLE_FILE_RETRY_DELAYS.get(attempt as usize - 1).copied()
}

/// Init refusals that a retry cannot fix (bad token, forbidden target, too large, invalid request).
fn is_permanent_init_refusal(status: reqwest::StatusCode) -> bool {
    matches!(status.as_u16(), 400 | 401 | 403 | 404 | 413 | 422)
}

/// Map the control plane's relay-v2 init refusal codes to an actionable message.
fn describe_relay_v2_init_failure(status: reqwest::StatusCode, detail: &str) -> String {
    match detail {
        "target_relay_v2_offline" => {
            "the target device's relay-v2 receiver is offline (target_relay_v2_offline)".into()
        }
        "no_relay_v2_providers" => {
            "no relay-v2 relay provider is available right now (no_relay_v2_providers)".into()
        }
        "no_upload_target" => "no upload target device is configured (no_upload_target)".into(),
        "" => format!("relay-v2 init failed: HTTP {status}"),
        other => format!("relay-v2 init failed: HTTP {status}: {other}"),
    }
}

/// Zero-assemble v2 Cut-Through Micro-Chunk Relay push.
/// Returns once the target has verified and landed the file (`relay_v2`), or straight away when
/// the control plane reports the content already landed there (`relay_v2:instant`).
#[allow(clippy::too_many_arguments)]
async fn upload_relay_v2(
    job: &PreparedUploadJob,
    http: &Arc<Client>,
    api_base: &str,
    node_token: &str,
    target_node_id: &str,
    chunk_size: u64,
    chunk_concurrency: usize,
    store: &Arc<Mutex<HashMap<String, UploadTaskSnapshot>>>,
) -> anyhow::Result<String> {
    let max_providers = std::env::var("FOGNAS_RELAY_V2_MAX_PROVIDERS")
        .ok()
        .and_then(|v| v.trim().parse::<usize>().ok())
        .filter(|&v| v > 0)
        .unwrap_or_else(|| if job.size_bytes >= 32 * 1024 * 1024 { 6 } else { 4 });
    let resp = http
        .post(format!("{api_base}/desktop/relay-v2/init"))
        .header("X-Node-Token", node_token)
        .json(&serde_json::json!({
            "file_name": job.upload_file_name,
            "size_bytes": job.size_bytes,
            "content_hash": job.content_hash,
            "blake3_hash": job.blake3_hash,
            "chunk_size": chunk_size,
            "target_node_id": target_node_id,
            "target_folder": job.target_folder,
            "is_micro_bundle": job.is_micro_bundle,
            "dynamic_routing": true,
            "max_providers": max_providers,
            "dedup_in_flight": true,
        }))
        .send()
        .await?;

    let status = resp.status();
    if !status.is_success() {
        let body: serde_json::Value = resp.json().await.unwrap_or_default();
        let detail = body.get("detail").and_then(|v| v.as_str()).unwrap_or_default();
        let message = describe_relay_v2_init_failure(status, detail);
        if is_permanent_init_refusal(status) {
            return Err(PermanentUploadError(message).into());
        }
        anyhow::bail!("{message}");
    }
    let body: serde_json::Value = resp.json().await?;
    if body.get("already_landed").and_then(|v| v.as_bool()) == Some(true) {
        if let Some(s) = store.lock().unwrap().get_mut(&job.task_id) {
            s.done_bytes = job.size_bytes;
        }
        return Ok("relay_v2:instant".to_string());
    }
    if body.get("in_flight").and_then(|v| v.as_bool()) == Some(true) {
        // The same content is already on its way to this target (a duplicate file in the
        // batch, or another device): wait for that landing instead of sending it twice.
        let transfer_id = body
            .get("transfer_id")
            .and_then(|v| v.as_str())
            .ok_or_else(|| anyhow::anyhow!("relay-v2 in-flight reply without transfer_id"))?
            .to_string();
        if let Some(s) = store.lock().unwrap().get_mut(&job.task_id) {
            s.status = "completing".into();
        }
        wait_for_relay_v2_landing(http, api_base, node_token, &transfer_id, IN_FLIGHT_WAIT).await?;
        if let Some(s) = store.lock().unwrap().get_mut(&job.task_id) {
            s.done_bytes = job.size_bytes;
        }
        return Ok("relay_v2:dedup".to_string());
    }

    let init: RelayV2InitResponse = serde_json::from_value(body)?;
    let transfer_id = init.transfer_id.clone();
    let chunk_ttl_secs = init.relay_chunk_ttl_seconds;
    let client = (**http).clone();
    let progress_store = Arc::clone(store);
    let task_id = job.task_id.clone();
    let on_progress: PushProgress = Arc::new(move |done, mbps| {
        if let Some(s) = progress_store.lock().unwrap().get_mut(&task_id) {
            s.done_bytes = done;
            s.speed_mbps = mbps;
        }
    });
    let ctrl = Arc::new(ControlClient::from_client(api_base, node_token, (**http).clone()));
    push_relay_v2_file_shared(
        &init,
        job.file_path.clone(),
        Arc::new(move |_url: &str| client.clone()),
        chunk_concurrency,
        Some(global_upload_pool()),
        Some(on_progress),
        Some(ctrl),
    )
    .await?;

    if let Some(s) = store.lock().unwrap().get_mut(&job.task_id) {
        s.status = "completing".into();
    }
    // Pushing to the relay is not delivery: chunks only live in provider RAM until the
    // NAS pulls them. Report success only once the NAS has verified and landed the file.
    let landing_deadline = Duration::from_secs(chunk_ttl_secs.unwrap_or(300) + 300);
    wait_for_relay_v2_landing(http, api_base, node_token, &transfer_id, landing_deadline).await?;

    Ok("relay_v2".to_string())
}

/// Upper bound for waiting on another upload of the same content; its own uploader enforces the
/// real deadlines and the session turns `failed` (or disappears) when that upload gives up.
const IN_FLIGHT_WAIT: Duration = Duration::from_secs(6 * 3600);

/// Poll the control plane until the target NAS reports the relay session landed or failed.
async fn wait_for_relay_v2_landing(
    http: &Client,
    api_base: &str,
    node_token: &str,
    transfer_id: &str,
    deadline: Duration,
) -> anyhow::Result<()> {
    let enc = utf8_percent_encode(transfer_id, NON_ALPHANUMERIC).to_string();
    let url = format!("{api_base}/desktop/relay-v2/{enc}");
    let started = Instant::now();
    let mut delay = Duration::from_millis(250);
    let mut consecutive_errors = 0u32;
    loop {
        match http
            .get(&url)
            .header("X-Node-Token", node_token)
            .timeout(Duration::from_secs(15))
            .send()
            .await
        {
            Ok(r) if r.status() == reqwest::StatusCode::NOT_FOUND => {
                anyhow::bail!("relay-v2 session {transfer_id} vanished from control plane before NAS confirmed landing");
            }
            Ok(r) if r.status().is_success() => {
                consecutive_errors = 0;
                let body: serde_json::Value = r.json().await.unwrap_or_default();
                match body.get("status").and_then(|v| v.as_str()) {
                    Some("landed") => return Ok(()),
                    Some("failed") => {
                        let why = body.get("error").and_then(|v| v.as_str()).unwrap_or("unknown error");
                        anyhow::bail!("NAS failed to land relay-v2 transfer: {why}");
                    }
                    _ => {}
                }
            }
            Ok(r) => {
                consecutive_errors += 1;
                tracing::warn!(%transfer_id, status = %r.status(), "relay-v2 status poll failed");
            }
            Err(err) => {
                consecutive_errors += 1;
                tracing::warn!(%transfer_id, error = %err, "relay-v2 status poll failed");
            }
        }
        if consecutive_errors >= 20 {
            anyhow::bail!("lost contact with control plane while waiting for NAS landing of {transfer_id}");
        }
        if started.elapsed() >= deadline {
            anyhow::bail!(
                "NAS did not confirm landing of {transfer_id} within {}s (is the NAS consumer online?)",
                deadline.as_secs()
            );
        }
        tokio::time::sleep(delay).await;
        delay = (delay * 2).min(Duration::from_secs(5));
    }
}

#[cfg(test)]
mod retry_tests {
    use super::*;

    #[test]
    fn whole_file_retry_stops_on_final_failures() {
        let transient = anyhow::anyhow!("relay-v2 session r2_x vanished from control plane");
        assert_eq!(whole_file_retry_delay(1, &transient), Some(Duration::from_secs(5)));
        assert_eq!(whole_file_retry_delay(2, &transient), Some(Duration::from_secs(15)));
        assert_eq!(whole_file_retry_delay(3, &transient), None);

        let refused: anyhow::Error = PermanentUploadError("relay-v2 init failed: HTTP 403".into()).into();
        assert_eq!(whole_file_retry_delay(1, &refused), None);
        assert_eq!(whole_file_retry_delay(1, &anyhow::anyhow!("cancelled")), None);

        assert!(is_permanent_init_refusal(reqwest::StatusCode::FORBIDDEN));
        assert!(!is_permanent_init_refusal(reqwest::StatusCode::CONFLICT));
        assert!(!is_permanent_init_refusal(reqwest::StatusCode::SERVICE_UNAVAILABLE));
    }
}
