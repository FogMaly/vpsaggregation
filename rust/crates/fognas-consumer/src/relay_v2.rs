//! v2 Cut-Through Micro-Chunk Relay consumer runner:
//! - Long-polls `GET /agent/v2/relay/{tid}/chunks/{idx}?wait_ms=15000` while Desktop is still pushing
//! - Dual-mirrored tail chunks automatically race across top 2 providers inside `GlobalTransferEngine`
//! - Immediately evicts each chunk via `DELETE /agent/v2/relay/{tid}/chunks/{idx}` after commit to keep VPS RAM flat
//! - Verifies full-file SHA-256 + optional BLAKE3, places/unpacks FGMB directly into Synology account volume, and notifies control plane.

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, RwLock};
use std::time::{Duration, Instant};

const DEFAULT_RECV_GLOBAL_LANES: usize = 16;
const GET_HEADER_GRACE_MS: u64 = 30_000;
const GET_BODY_STALL_SECS: u64 = 30;
const GET_HARD_CEILING_SECS: u64 = 600;

/// Machine-wide shared download pool: bounds total concurrent chunk GETs AND per-provider
/// concurrent GETs across ALL sessions running concurrently inside one consumer process.
/// Supports runtime `set_cap()` updates from D8 `set_limits` commands.
pub struct RelayV2RecvPool {
    cap: std::sync::atomic::AtomicUsize,
    active_global: Mutex<usize>,
    active_per_provider: Mutex<HashMap<String, usize>>,
}

struct ProviderLaneGuard {
    pool: Arc<RelayV2RecvPool>,
    provider_id: String,
}

impl Drop for ProviderLaneGuard {
    fn drop(&mut self) {
        {
            let mut map = self.pool.active_per_provider.lock().unwrap();
            if let Some(cnt) = map.get_mut(&self.provider_id) {
                *cnt = cnt.saturating_sub(1);
                if *cnt == 0 {
                    map.remove(&self.provider_id);
                }
            }
        }
        let mut g = self.pool.active_global.lock().unwrap();
        *g = g.saturating_sub(1);
    }
}

impl RelayV2RecvPool {
    pub fn new(max_lanes: usize) -> Arc<Self> {
        Arc::new(Self {
            cap: std::sync::atomic::AtomicUsize::new(max_lanes.max(1)),
            active_global: Mutex::new(0),
            active_per_provider: Mutex::new(HashMap::new()),
        })
    }

    pub fn set_cap(&self, max_lanes: usize) {
        self.cap
            .store(max_lanes.max(1), std::sync::atomic::Ordering::Release);
    }

    pub fn cap(&self) -> usize {
        self.cap.load(std::sync::atomic::Ordering::Acquire)
    }

    pub fn active_total(&self) -> usize {
        *self.active_global.lock().unwrap()
    }

    pub fn available_lanes(&self) -> usize {
        self.cap().saturating_sub(self.active_total())
    }

    pub fn active_per_provider_snapshot(&self) -> HashMap<String, usize> {
        self.active_per_provider.lock().unwrap().clone()
    }

    fn active_for(&self, provider_id: &str) -> usize {
        self.active_per_provider
            .lock()
            .unwrap()
            .get(provider_id)
            .copied()
            .unwrap_or(0)
    }

    fn try_acquire(self: &Arc<Self>, provider_id: &str, provider_cap: usize) -> Option<ProviderLaneGuard> {
        let mut g = self.active_global.lock().unwrap();
        if *g >= self.cap() {
            return None;
        }
        let mut map = self.active_per_provider.lock().unwrap();
        let cur = map.get(provider_id).copied().unwrap_or(0);
        if cur >= provider_cap.max(1) {
            return None;
        }
        *g += 1;
        map.insert(provider_id.to_string(), cur + 1);
        drop(map);
        drop(g);
        Some(ProviderLaneGuard {
            pool: Arc::clone(self),
            provider_id: provider_id.to_string(),
        })
    }
}

use bytes::BytesMut;
use fognas_proto::hash::{normalize_blake3_hex, normalize_sha256_hash, DualHasher};
use fognas_proto::schema::{
    RelayV2CompleteRequest, RelayV2ConsumerProvider, RelayV2PendingSession, RelayV2ProviderStat,
    RelayV2UnpackedEntry,
};
use fognas_scheduler::racer::{
    BoxFetchFuture, ChunkFetchError, ChunkFetchRequest, ChunkFetchResult, ChunkFetcher,
    ChunkProgressTracker,
};
use fognas_scheduler::{EngineFileJob, EngineJobOutcome, GlobalTransferEngine, ProviderConfig, WorkChunk};
use fognas_storage::staging::{
    CompletedChunkMeta, StagingFile, DEFAULT_CHECKPOINT_FLUSH_INTERVAL,
};
use fognas_storage::unpack::{file_is_fgmb_bundle, unpack_fgmb_into_volume};
use fognas_storage::volume::{
    file_into_account_volume, resolve_volume_folder_routing, sanitize_library_filename,
    select_volume_root, VolumePlacementTarget, CAS_DIRNAME,
};
use reqwest::{Certificate, Client, StatusCode};
use tokio_util::sync::CancellationToken;

use crate::control::ControlClient;
use crate::runner::{ConsumerRuntimeConfig, PlanExecutionResult};

/// Python `is_reverse_relay_endpoint`: `{origin}/r/{node_id}/agent/...` with no query,
/// fragment, control characters or dot/empty path segments.
fn is_reverse_relay_endpoint(url: &str, origin: &str) -> bool {
    let Some(rest) = url.strip_prefix(origin).and_then(|r| r.strip_prefix("/r/")) else {
        return false;
    };
    if url.bytes().any(|b| b < 33 || b == 127) || url.contains(['?', '#', '\\']) {
        return false;
    }
    let mut parts = rest.split('/');
    let node_ok = parts.next().is_some_and(|n| {
        n.len() <= 56
            && n.as_bytes().first().is_some_and(u8::is_ascii_lowercase)
            && n.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
    });
    if !node_ok || parts.next() != Some("agent") {
        return false;
    }
    let tail: Vec<&str> = parts.collect();
    !tail.is_empty()
        && tail.iter().all(|seg| {
            let decoded = percent_encoding::percent_decode_str(seg).decode_utf8_lossy();
            !matches!(decoded.as_ref(), "" | "." | "..") && !decoded.contains(['/', '\\'])
        })
}

#[derive(Debug, Clone)]
struct RelayV2JobCtx {
    providers: HashMap<String, RelayV2ConsumerProvider>,
    chunk_providers: HashMap<u32, Vec<String>>,
}

pub struct RelayV2ChunkFetcher {
    /// Provider client: when a provider CA is configured it is the ONLY trust anchor
    /// (no public/native roots), matching the Python consumer's private-CA pinning.
    http: Client,
    /// Public-roots client used solely for the control plane's reverse-relay routes
    /// (`{origin}/r/{node}/agent/...`), which present the origin's public certificate.
    public_http: Option<Client>,
    reverse_relay_origin: Option<String>,
    jobs: RwLock<HashMap<String, Arc<RelayV2JobCtx>>>,
    long_poll_wait_ms: u64,
    max_chunk_wait: Duration,
}

impl RelayV2ChunkFetcher {
    pub fn new(
        provider_ca_file: Option<&Path>,
        long_poll_wait_ms: u64,
        max_chunk_wait: Duration,
    ) -> anyhow::Result<Self> {
        let mut builder = Self::base_builder();
        if let Some(ca) = provider_ca_file {
            if !ca.is_file() {
                anyhow::bail!("configured provider CA bundle does not exist: {}", ca.display());
            }
            let pem = std::fs::read(ca)?;
            builder = builder.tls_built_in_root_certs(false);
            for cert in Certificate::from_pem_bundle(&pem)? {
                builder = builder.add_root_certificate(cert);
            }
        }
        Ok(Self {
            http: builder.build()?,
            public_http: None,
            reverse_relay_origin: None,
            jobs: RwLock::new(HashMap::new()),
            long_poll_wait_ms: long_poll_wait_ms.clamp(1000, 25_000),
            max_chunk_wait,
        })
    }

    fn base_builder() -> reqwest::ClientBuilder {
        let mut builder = Client::builder()
            .user_agent("FogNAS-Rust-Consumer-RelayV2/0.1.0")
            .connect_timeout(Duration::from_secs(15))
            .pool_max_idle_per_host(64)
            .tcp_nodelay(true)
            .redirect(reqwest::redirect::Policy::none());
        if !fognas_proto::use_system_proxy() {
            builder = builder.no_proxy();
        }
        builder
    }

    /// Allow public-CA TLS for reverse-relay routes under this canonical HTTPS origin.
    pub fn with_reverse_relay_origin(mut self, origin: Option<&str>) -> anyhow::Result<Self> {
        let origin = origin.map(|o| o.trim().trim_end_matches('/')).filter(|o| !o.is_empty());
        if let Some(origin) = origin {
            if !origin.starts_with("https://") || origin[8..].contains(['/', '?', '#', '@']) {
                anyhow::bail!("reverse relay origin must be a canonical https://host[:port] origin");
            }
            self.public_http = Some(Self::base_builder().build()?);
            self.reverse_relay_origin = Some(origin.to_string());
        }
        Ok(self)
    }

    /// Client for a provider URL; also used to push chunks when this device sends a fetch.
    pub fn client_for(&self, url: &str) -> Client {
        match (&self.public_http, &self.reverse_relay_origin) {
            (Some(public), Some(origin)) if is_reverse_relay_endpoint(url, origin) => public.clone(),
            _ => self.http.clone(),
        }
    }

    fn register_session(&self, sess: &RelayV2PendingSession) {
        let providers = sess
            .providers
            .iter()
            .map(|p| (p.provider_id.clone(), p.clone()))
            .collect();
        let chunk_providers = sess
            .chunk_routes
            .iter()
            .map(|r| (r.chunk_index, r.provider_ids.clone()))
            .collect();
        self.jobs.write().unwrap().insert(
            sess.transfer_id.clone(),
            Arc::new(RelayV2JobCtx {
                providers,
                chunk_providers,
            }),
        );
    }

    fn unregister_session(&self, transfer_id: &str) {
        self.jobs.write().unwrap().remove(transfer_id);
    }

    /// Fire-and-forget eviction of a committed chunk from all providers holding it (keeps VPS RAM near 0).
    pub fn evict_chunk_background(&self, transfer_id: &str, chunk_index: u32) {
        let pids = {
            let jobs = self.jobs.read().unwrap();
            let Some(ctx) = jobs.get(transfer_id) else {
                return;
            };
            ctx.chunk_providers.get(&chunk_index).cloned().unwrap_or_default()
        };
        self.evict_chunk_from_providers(transfer_id, chunk_index, pids);
    }

    /// Fire-and-forget eviction of a committed chunk from explicit provider IDs (used by dynamic routing).
    pub fn evict_chunk_from_providers(
        &self,
        transfer_id: &str,
        chunk_index: u32,
        provider_ids: Vec<String>,
    ) {
        if provider_ids.is_empty() {
            return;
        }
        let Some(ctx) = self.jobs.read().unwrap().get(transfer_id).cloned() else {
            return;
        };
        let mut delete_jobs = Vec::new();
        for pid in provider_ids {
            if let Some(p) = ctx.providers.get(&pid) {
                let url = p
                    .delete_url_template
                    .replace("{chunk_index}", &chunk_index.to_string());
                let http = self.client_for(&url);
                delete_jobs.push((http, url, p.relay_ack_token.clone()));
            }
        }
        tokio::spawn(async move {
            for (http, url, tok) in delete_jobs {
                let _ = http
                    .delete(&url)
                    .bearer_auth(&tok)
                    .timeout(Duration::from_secs(8))
                    .send()
                    .await;
            }
        });
    }

    /// Fire-and-forget full-transfer eviction (`DELETE /agent/v2/relay/{tid}`) across EVERY
    /// provider in the session. Called on both normal completion and failure/abort so abandoned
    /// sessions never leave stale chunks occupying 1H1G VPS RAM or spill disk for an hour.
    pub fn evict_transfer_background(&self, transfer_id: &str) {
        let Some(ctx) = self.jobs.read().unwrap().get(transfer_id).cloned() else {
            return;
        };
        let mut delete_jobs = Vec::with_capacity(ctx.providers.len());
        for p in ctx.providers.values() {
            let transfer_url = p
                .delete_url_template
                .split("/chunks/")
                .next()
                .unwrap_or(&p.delete_url_template)
                .to_string();
            let http = self.client_for(&transfer_url);
            delete_jobs.push((http, transfer_url, p.relay_ack_token.clone()));
        }
        tokio::spawn(async move {
            for (http, url, tok) in delete_jobs {
                let _ = http
                    .delete(&url)
                    .bearer_auth(&tok)
                    .timeout(Duration::from_secs(10))
                    .send()
                    .await;
            }
        });
    }

    /// Fetch and verify one micro-chunk directly from a specific provider (used by dynamic routing).
    pub async fn fetch_chunk_from_provider(
        &self,
        transfer_id: &str,
        chunk_index: u32,
        expected_length: u64,
        provider_id: &str,
        wait_ms: u64,
        max_wait: Duration,
        cancel: CancellationToken,
    ) -> Result<(bytes::Bytes, Duration), ChunkFetchError> {
        let ctx_opt = self.jobs.read().unwrap().get(transfer_id).cloned();
        let Some(ctx) = ctx_opt else {
            return Err(ChunkFetchError::Fatal("missing relay_v2 job context".into()));
        };
        let Some(prov) = ctx.providers.get(provider_id) else {
            return Err(ChunkFetchError::Network(format!(
                "unknown relay_v2 provider {provider_id}"
            )));
        };
        let base_url = prov
            .get_url_template
            .replace("{chunk_index}", &chunk_index.to_string());
        let url = format!("{base_url}?wait_ms={wait_ms}");
        let http = self.client_for(&base_url);
        let deadline = Instant::now() + max_wait;

        let mut saw_404 = false;
        loop {
            if Instant::now() >= deadline {
                if saw_404 {
                    return Err(ChunkFetchError::Network(format!(
                        "not_found: relay_v2 chunk {chunk_index} absent on {provider_id} for {:?}",
                        max_wait
                    )));
                }
                return Err(ChunkFetchError::Timeout(format!(
                    "relay_v2 chunk {chunk_index} did not arrive on {provider_id} within {:?}",
                    max_wait
                )));
            }
            let started = Instant::now();
            let resp = tokio::select! {
                _ = cancel.cancelled() => return Err(ChunkFetchError::Cancelled),
                res = tokio::time::timeout(
                    Duration::from_millis(wait_ms + GET_HEADER_GRACE_MS),
                    http.get(&url).bearer_auth(&prov.relay_get_token).send(),
                ) => {
                    match res {
                        Ok(Ok(r)) => r,
                        Ok(Err(e)) => return Err(ChunkFetchError::Network(e.to_string())),
                        Err(_) => return Err(ChunkFetchError::Timeout("relay_v2 header stall".into())),
                    }
                }
            };

            if resp.status() == StatusCode::NOT_FOUND {
                saw_404 = true;
                tokio::select! {
                    _ = cancel.cancelled() => return Err(ChunkFetchError::Cancelled),
                    _ = tokio::time::sleep(Duration::from_millis(150)) => continue,
                }
            }
            if crate::relay_v2_send::is_relay_backpressure(resp.status()) {
                return Err(ChunkFetchError::Network(format!(
                    "backpressure: relay_v2 provider {provider_id} returned HTTP {}",
                    resp.status()
                )));
            }
            if !resp.status().is_success() {
                return Err(ChunkFetchError::Network(format!(
                    "relay_v2 provider {provider_id} returned HTTP {}",
                    resp.status()
                )));
            }

            let hdr_sha = resp
                .headers()
                .get("x-chunk-sha256")
                .and_then(|v| v.to_str().ok())
                .map(ToOwned::to_owned);
            let hdr_b3 = resp
                .headers()
                .get("x-fognas-blake3")
                .and_then(|v| v.to_str().ok())
                .map(ToOwned::to_owned);

            let mut resp = resp;
            let mut buf = BytesMut::with_capacity(expected_length as usize);
            // True stall-based timeout: abort ONLY when zero bytes arrive for 30s (never kill
            // a slower-but-flowing stream under load!), with a generous 600s hard safety ceiling.
            let hard_deadline = Instant::now() + Duration::from_secs(GET_HARD_CEILING_SECS);
            loop {
                let remain = hard_deadline.saturating_duration_since(Instant::now());
                if remain.is_zero() {
                    return Err(ChunkFetchError::Timeout("relay_v2 body exceeded 600s ceiling".into()));
                }
                let piece = tokio::select! {
                    _ = cancel.cancelled() => return Err(ChunkFetchError::Cancelled),
                    res = tokio::time::timeout(Duration::from_secs(GET_BODY_STALL_SECS).min(remain), resp.chunk()) => {
                        match res {
                            Ok(Ok(c)) => c,
                            Ok(Err(e)) => return Err(ChunkFetchError::Network(e.to_string())),
                            Err(_) => return Err(ChunkFetchError::Timeout("relay_v2 body stalled 30s".into())),
                        }
                    }
                };
                match piece {
                    Some(b) => buf.extend_from_slice(&b),
                    None => break,
                }
            }

            let bytes = buf.freeze();
            if bytes.len() as u64 != expected_length {
                return Err(ChunkFetchError::Network(format!(
                    "relay_v2 length mismatch: expected {expected_length} got {}",
                    bytes.len()
                )));
            }

            if hdr_sha.is_some() || hdr_b3.is_some() {
                let digest = DualHasher::hash_bytes(&bytes);
                if let Some(exp_sha) = hdr_sha {
                    let norm = normalize_sha256_hash(&exp_sha)
                        .map_err(|e| ChunkFetchError::Integrity(e.to_string()))?;
                    if digest.sha256_prefixed != norm {
                        return Err(ChunkFetchError::Integrity(
                            "relay_v2 chunk sha256 mismatch".into(),
                        ));
                    }
                }
                if let Some(exp_b3) = hdr_b3 {
                    let norm = normalize_blake3_hex(&exp_b3)
                        .map_err(|e| ChunkFetchError::Integrity(e.to_string()))?;
                    if digest.blake3_hex != norm {
                        return Err(ChunkFetchError::Integrity(
                            "relay_v2 chunk blake3 mismatch".into(),
                        ));
                    }
                }
            }

            return Ok((bytes, started.elapsed()));
        }
    }
}

impl ChunkFetcher for RelayV2ChunkFetcher {
    fn fetch<'a>(
        &'a self,
        req: ChunkFetchRequest,
        cancel: CancellationToken,
        progress: Arc<ChunkProgressTracker>,
    ) -> BoxFetchFuture<'a> {
        let ctx_opt = self.jobs.read().unwrap().get(&req.job_id).cloned();
        let wait_ms = self.long_poll_wait_ms;
        let max_wait = self.max_chunk_wait;

        Box::pin(async move {
            let Some(ctx) = ctx_opt else {
                return Err(ChunkFetchError::Fatal("missing relay_v2 job context".into()));
            };
            let Some(prov) = ctx.providers.get(&req.provider_id) else {
                return Err(ChunkFetchError::Network(format!(
                    "unknown relay_v2 provider {}",
                    req.provider_id
                )));
            };
            let chunk_index = req.chunk_id.strip_prefix("r2_c").unwrap_or(&req.chunk_id);
            let base_url = prov.get_url_template.replace("{chunk_index}", chunk_index);
            let url = format!("{base_url}?wait_ms={wait_ms}");
            let http = self.client_for(&base_url);
            let deadline = Instant::now() + max_wait;

            loop {
                if Instant::now() >= deadline {
                    return Err(ChunkFetchError::Timeout(format!(
                        "relay_v2 chunk {chunk_index} did not arrive within {:?}",
                        max_wait
                    )));
                }
                let started = Instant::now();
                let resp = tokio::select! {
                    _ = cancel.cancelled() => return Err(ChunkFetchError::Cancelled),
                    res = tokio::time::timeout(
                        Duration::from_millis(wait_ms + 10_000),
                        http.get(&url).bearer_auth(&prov.relay_get_token).send(),
                    ) => {
                        match res {
                            Ok(Ok(r)) => r,
                            Ok(Err(e)) => return Err(ChunkFetchError::Network(e.to_string())),
                            Err(_) => return Err(ChunkFetchError::Timeout("relay_v2 long-poll timeout".into())),
                        }
                    }
                };

                if resp.status() == StatusCode::NOT_FOUND {
                    // Chunk not uploaded yet during this long-poll window -> loop & wait again
                    tokio::select! {
                        _ = cancel.cancelled() => return Err(ChunkFetchError::Cancelled),
                        _ = tokio::time::sleep(Duration::from_millis(120)) => continue,
                    }
                }
                if !resp.status().is_success() {
                    return Err(ChunkFetchError::Network(format!(
                        "relay_v2 provider {} returned HTTP {}",
                        req.provider_id,
                        resp.status()
                    )));
                }

                let ttfb = started.elapsed();
                let hdr_sha = resp
                    .headers()
                    .get("x-chunk-sha256")
                    .and_then(|v| v.to_str().ok())
                    .map(ToOwned::to_owned);
                let hdr_b3 = resp
                    .headers()
                    .get("x-fognas-blake3")
                    .and_then(|v| v.to_str().ok())
                    .map(ToOwned::to_owned);

                let mut resp = resp;
                let mut buf = BytesMut::with_capacity(req.length as usize);
                // Cap total body read time once headers arrive so a 0.07 Mbps trickle link
                // cannot stall a lane for 15+ minutes by dripping a few KB every second.
                let body_deadline = Instant::now() + Duration::from_secs(90);
                loop {
                    let remain = body_deadline.saturating_duration_since(Instant::now());
                    if remain.is_zero() {
                        return Err(ChunkFetchError::Timeout("relay_v2 body transfer too slow".into()));
                    }
                    let piece = tokio::select! {
                        _ = cancel.cancelled() => return Err(ChunkFetchError::Cancelled),
                        res = tokio::time::timeout(Duration::from_secs(20).min(remain), resp.chunk()) => {
                            match res {
                                Ok(Ok(c)) => c,
                                Ok(Err(e)) => return Err(ChunkFetchError::Network(e.to_string())),
                                Err(_) => return Err(ChunkFetchError::Timeout("relay_v2 body stall".into())),
                            }
                        }
                    };
                    match piece {
                        Some(b) => {
                            buf.extend_from_slice(&b);
                            progress.add_bytes(b.len() as u64, started.elapsed().as_millis() as u64);
                        }
                        None => break,
                    }
                }

                let bytes = buf.freeze();
                if bytes.len() as u64 != req.length {
                    return Err(ChunkFetchError::Network(format!(
                        "relay_v2 length mismatch: expected {} got {}",
                        req.length,
                        bytes.len()
                    )));
                }

                // Verify headers via DualHasher in a single pass
                if hdr_sha.is_some() || hdr_b3.is_some() {
                    let digest = DualHasher::hash_bytes(&bytes);
                    if let Some(exp_sha) = hdr_sha {
                        let norm = normalize_sha256_hash(&exp_sha)
                            .map_err(|e| ChunkFetchError::Integrity(e.to_string()))?;
                        if digest.sha256_prefixed != norm {
                            return Err(ChunkFetchError::Integrity(
                                "relay_v2 chunk sha256 mismatch".into(),
                            ));
                        }
                    }
                    if let Some(exp_b3) = hdr_b3 {
                        let norm = normalize_blake3_hex(&exp_b3)
                            .map_err(|e| ChunkFetchError::Integrity(e.to_string()))?;
                        if digest.blake3_hex != norm {
                            return Err(ChunkFetchError::Integrity(
                                "relay_v2 chunk blake3 mismatch".into(),
                            ));
                        }
                    }
                }

                return Ok(ChunkFetchResult { bytes, ttfb });
            }
        })
    }
}

fn resolve_v2_volume_target(
    sess: &RelayV2PendingSession,
    cfg: &ConsumerRuntimeConfig,
) -> Option<VolumePlacementTarget> {
    if cfg.volume_roots.is_empty() {
        return None;
    }
    let vol_names: HashSet<String> = cfg.volume_roots.iter().map(|(n, _)| n.clone()).collect();
    let (pref_vol, account, inner_folder) = resolve_volume_folder_routing(
        sess.target_folder.as_deref(),
        None,
        None,
        &vol_names,
        Some(&cfg.default_account),
    )
    .unwrap_or_else(|_| (None, Some(cfg.default_account.clone()), None));

    let account = account?;
    let (volume_name, volume_root) = select_volume_root(
        &cfg.volume_roots,
        pref_vol.as_deref(),
        cfg.default_volume.as_deref(),
        sess.size_bytes,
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

/// Content-addressed staging names (`<dir>|sha256:<hex>`) currently owned by a live session.
fn staging_registry() -> &'static Mutex<HashSet<String>> {
    static REGISTRY: std::sync::OnceLock<Mutex<HashSet<String>>> = std::sync::OnceLock::new();
    REGISTRY.get_or_init(|| Mutex::new(HashSet::new()))
}

const DUP_STAGING_DIRNAME: &str = ".fognas-r2-dup";

/// Ownership of a session's staging location.
///
/// Staging files are named by content hash so a retried transfer resumes the earlier `.part`.
/// Two live sessions for the same content (duplicate files in one upload batch) would then
/// share one `.part`/`.ckpt.json`, and the first to finish renames it away under the second.
/// The first session owns the shared name; a concurrent one stages in its own directory.
struct StagingClaim {
    key: Option<String>,
    canonical_dir: PathBuf,
    dup_dir: Option<PathBuf>,
}

impl StagingClaim {
    fn acquire(staging_dir: &Path, content_hash: &str, transfer_id: &str) -> Self {
        let hash = normalize_sha256_hash(content_hash).unwrap_or_else(|_| content_hash.to_string());
        let key = format!("{}|{hash}", staging_dir.display());
        if staging_registry().lock().unwrap().insert(key.clone()) {
            return Self { key: Some(key), canonical_dir: staging_dir.to_path_buf(), dup_dir: None };
        }
        let safe_tid: String = transfer_id
            .chars()
            .map(|c| if c.is_ascii_alphanumeric() || c == '_' || c == '-' { c } else { '_' })
            .collect();
        Self {
            key: None,
            canonical_dir: staging_dir.to_path_buf(),
            dup_dir: Some(staging_dir.join(DUP_STAGING_DIRNAME).join(safe_tid)),
        }
    }

    fn dir(&self) -> &Path {
        self.dup_dir.as_deref().unwrap_or(&self.canonical_dir)
    }

    /// A verified file still inside the private directory moves to the shared location; if the
    /// concurrent session already put the same content there, this copy is dropped instead.
    fn settle(&mut self, landed: PathBuf) -> PathBuf {
        let Some(dup) = self.dup_dir.as_deref() else {
            return landed;
        };
        if !landed.starts_with(dup) {
            return landed;
        }
        let Some(name) = landed.file_name() else {
            return landed;
        };
        let canonical = self.canonical_dir.join(name);
        if canonical.is_file() {
            let _ = std::fs::remove_file(&landed);
            return canonical;
        }
        match std::fs::rename(&landed, &canonical) {
            Ok(()) => canonical,
            Err(err) => {
                tracing::warn!(path = %landed.display(), error = %err, "could not move duplicate staging file; keeping it");
                // The reported landing points inside the private directory: never delete it.
                self.dup_dir = None;
                landed
            }
        }
    }
}

impl Drop for StagingClaim {
    fn drop(&mut self) {
        if let Some(key) = self.key.take() {
            staging_registry().lock().unwrap().remove(&key);
        }
        if let Some(dup) = self.dup_dir.take() {
            // Holds at most this session's own `.part`/`.ckpt.json` once settled.
            let _ = std::fs::remove_dir_all(&dup);
        }
    }
}

/// Called after each committed chunk: (transfer_id, bytes received so far in this run).
pub type RelayV2ReceiveProgress = Arc<dyn Fn(&str, u64) + Send + Sync>;

/// Pull 1..N live v2 Cut-Through Relay sessions concurrently inside one Global Lane Pool!
pub async fn execute_relay_v2_batch(
    sessions: Vec<RelayV2PendingSession>,
    control: Arc<ControlClient>,
    fetcher: Arc<RelayV2ChunkFetcher>,
    cfg: &ConsumerRuntimeConfig,
) -> anyhow::Result<Vec<PlanExecutionResult>> {
    execute_relay_v2_batch_with_progress(sessions, control, fetcher, cfg, None).await
}

#[derive(Debug, Default)]
struct RecvProviderPerf {
    ewma_mbps: f64,
    bytes_ok: u64,
    ms_ok: u64,
    chunks_ok: u64,
    chunks_failed: u64,
}

impl RecvProviderPerf {
    fn record_ok(&mut self, bytes: u64, elapsed_ms: u64) {
        let secs = (elapsed_ms.max(1) as f64) / 1000.0;
        let sample = (bytes as f64) * 8.0 / secs / 1_000_000.0;
        self.ewma_mbps = if self.chunks_ok == 0 {
            sample
        } else {
            0.65 * self.ewma_mbps + 0.35 * sample
        };
        self.bytes_ok += bytes;
        self.ms_ok += elapsed_ms.max(1);
        self.chunks_ok += 1;
    }

    fn avg_mbps(&self) -> f64 {
        if self.ms_ok > 0 && self.bytes_ok > 0 {
            let mbps = (self.bytes_ok as f64) * 8.0 / (self.ms_ok as f64 / 1000.0) / 1_000_000.0;
            (mbps * 100.0).round() / 100.0
        } else {
            (self.ewma_mbps * 100.0).round() / 100.0
        }
    }

    fn to_stat(&self) -> RelayV2ProviderStat {
        RelayV2ProviderStat {
            mbps: self.avg_mbps(),
            chunks_ok: self.chunks_ok,
            chunks_failed: self.chunks_failed,
        }
    }
}

/// Shared verify -> unpack/place -> report completion helper for both static & dynamic sessions.
#[allow(clippy::too_many_arguments)]
async fn finalize_and_report_v2_session(
    sess: RelayV2PendingSession,
    volume_target: Option<VolumePlacementTarget>,
    staging: Arc<StagingFile>,
    mut claim: StagingClaim,
    outcome: EngineJobOutcome,
    provider_stats: HashMap<String, RelayV2ProviderStat>,
    control: &ControlClient,
    fetcher: &RelayV2ChunkFetcher,
) -> PlanExecutionResult {
    let mut landed_path: Option<PathBuf> = None;
    let mut unpacked_files: Vec<PathBuf> = Vec::new();
    let mut unpacked_entries: Vec<RelayV2UnpackedEntry> = Vec::new();
    let mut final_success = outcome.success;
    let mut final_error = outcome.error.clone();

    if outcome.success {
        let expected_hash = sess.content_hash.clone();
        let expected_b3 = sess.blake3_hash.clone();
        let finalized = match Arc::try_unwrap(staging) {
            Ok(staging_owned) => tokio::task::spawn_blocking(move || {
                staging_owned.verify_and_finalize(&expected_hash)
            })
            .await
            .map_err(|e| anyhow::anyhow!("finalize task panicked: {e}"))
            .and_then(|r| r.map_err(anyhow::Error::from)),
            Err(_) => Err(anyhow::anyhow!("staging Arc still referenced")),
        };

        match finalized {
            Ok((verified_path, digest)) => {
                if let Some(exp_b3) = expected_b3 {
                    if let Ok(norm_b3) = normalize_blake3_hex(&exp_b3) {
                        if digest.blake3_hex != norm_b3 {
                            final_success = false;
                            final_error = Some("full-file BLAKE3 mismatch".into());
                        }
                    }
                }
                if final_success {
                    let is_bundle = sess.is_micro_bundle
                        || file_is_fgmb_bundle(&verified_path).unwrap_or(false);
                    if is_bundle {
                        if let Some(ref vt) = volume_target {
                            match unpack_fgmb_into_volume(&verified_path, vt, true) {
                                Ok(unpacked) => {
                                    unpacked_entries = unpacked
                                        .iter()
                                        .map(|u| RelayV2UnpackedEntry {
                                            rel_path: u.rel_path.clone(),
                                            landed_path: u.landed_path.to_string_lossy().to_string(),
                                            size_bytes: u.size_bytes,
                                            content_hash: u.sha256_prefixed.clone(),
                                        })
                                        .collect();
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
                    } else if let Some(ref vt) = volume_target {
                        let fallback = sess.content_hash.replace(':', "_");
                        let clean =
                            sanitize_library_filename(Some(&sess.file_name), &fallback);
                        match file_into_account_volume(&verified_path, vt, &clean) {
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
            }
            Err(err) => {
                final_success = false;
                final_error = Some(err.to_string());
            }
        }
    }

    fetcher.unregister_session(&sess.transfer_id);
    landed_path = landed_path.map(|p| claim.settle(p));
    drop(claim);

    let duration_ms = outcome.duration.as_millis().max(1) as u64;
    let avg_mbps = if final_success {
        ((outcome.bytes_transferred as f64) * 8.0 / (duration_ms as f64 / 1000.0) / 1_000_000.0
            * 100.0)
            .round()
            / 100.0
    } else {
        0.0
    };

    report_completion(
        control,
        &sess.transfer_id,
        &RelayV2CompleteRequest {
            success: final_success,
            landed_path: landed_path.as_ref().map(|p| p.to_string_lossy().to_string()),
            unpacked_files: unpacked_files
                .iter()
                .map(|p| p.to_string_lossy().to_string())
                .collect(),
            unpacked_entries,
            bytes_transferred: outcome.bytes_transferred,
            duration_ms,
            avg_mbps,
            error: final_error,
            provider_stats,
        },
    )
    .await;

    PlanExecutionResult {
        plan_id: sess.transfer_id,
        success: final_success,
        landed_path,
        unpacked_files,
        outcome,
    }
}

/// Pull one dynamically-routed relay-v2 session by polling `/chunks-ready`, dispatching
/// concurrent GETs from the exact providers holding each chunk, racing mirrored tails, and
/// evicting every copy right after commit.
async fn execute_dynamic_relay_v2_session(
    sess: RelayV2PendingSession,
    control: Arc<ControlClient>,
    fetcher: Arc<RelayV2ChunkFetcher>,
    cfg: ConsumerRuntimeConfig,
    recv_pool: Arc<RelayV2RecvPool>,
    on_progress: Option<RelayV2ReceiveProgress>,
) -> Option<PlanExecutionResult> {
    let volume_target = resolve_v2_volume_target(&sess, &cfg);
    let staging_dir = volume_target
        .as_ref()
        .map(|v| v.staging_dir.clone())
        .unwrap_or_else(|| cfg.output_dir.clone());

    let claim = StagingClaim::acquire(&staging_dir, &sess.content_hash, &sess.transfer_id);
    let staging = match StagingFile::open_or_resume(
        claim.dir(),
        &sess.transfer_id,
        &sess.content_hash,
        sess.size_bytes,
        DEFAULT_CHECKPOINT_FLUSH_INTERVAL,
    ) {
        Ok(st) => Arc::new(st),
        Err(err) => {
            report_failed_before_start(
                &control,
                &sess.transfer_id,
                format!("staging open failed: {err}"),
            )
            .await;
            return None;
        }
    };

    fetcher.register_session(&sess);

    let tid = sess.transfer_id.clone();
    let total_chunks = sess.chunk_routes.len();
    let chunk_meta: HashMap<u32, (u64, u64)> = sess
        .chunk_routes
        .iter()
        .map(|r| (r.chunk_index, (r.offset, r.length)))
        .collect();
    let prov_caps: HashMap<String, usize> = sess
        .providers
        .iter()
        .map(|p| (p.provider_id.clone(), p.parallelism_cap.clamp(1, 6)))
        .collect();

    struct DynamicFetchDone {
        chunk_index: u32,
        provider_id: String,
        was_hedged: bool,
        res: Result<(bytes::Bytes, Duration), ChunkFetchError>,
    }

    let (done_tx, mut done_rx) = tokio::sync::mpsc::unbounded_channel::<DynamicFetchDone>();
    let mut completed: HashSet<u32> = HashSet::with_capacity(total_chunks);
    let mut pending_cp_acks: Vec<u32> = Vec::with_capacity(16);
    let mut last_ack_flush = Instant::now();
    let mut available: HashMap<u32, Vec<String>> = HashMap::with_capacity(total_chunks);
    let mut in_flight: HashMap<u32, HashSet<String>> = HashMap::new();
    let mut chunk_cancels: HashMap<u32, CancellationToken> = HashMap::new();
    let mut retries: HashMap<(u32, String), u32> = HashMap::new();
    let mut bp_retries: HashMap<(u32, String), u32> = HashMap::new();
    let mut not_found_after_done: HashMap<(u32, String), u32> = HashMap::new();
    let mut backoff_until: HashMap<(u32, String), Instant> = HashMap::new();
    let mut prov_perf: HashMap<String, RecvProviderPerf> = HashMap::new();
    let mut providers_used: HashMap<String, String> = HashMap::new();

    let started = Instant::now();
    let mut last_activity = Instant::now();
    let stall_timeout = Duration::from_secs(900);
    let mut cursor: usize = 0;
    let mut uploader_done = false;
    let mut consec_poll_errors = 0u32;
    let mut total_in_flight = 0usize;
    let mut active_lanes_peak = 0usize;
    let mut hedged_wins = 0u64;
    let mut bytes_transferred = 0u64;
    let mut fatal_error: Option<String> = None;

    // Chunks live on relays for 1 hour (3600s); never abandon live data after just 5 blips!
    // Keep retrying with capped exponential backoff unless the chunk is genuinely gone (404 x3).
    const MAX_CHUNK_RETRIES_PER_PROVIDER: u32 = 40;
    const MAX_BP_RETRIES_PER_PROVIDER: u32 = 120;
    const MAX_NOT_FOUND_AFTER_DONE: u32 = 3;

    let mut poll_tick = tokio::time::interval(Duration::from_millis(120));
    poll_tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);

    while completed.len() < total_chunks {
        // 1. Dispatch ready chunks onto the machine-wide shared recv_pool
        let now = Instant::now();
        let mut unstarted: Vec<u32> = available
            .keys()
            .copied()
            .filter(|idx| {
                !completed.contains(idx)
                    && in_flight.get(idx).map_or(true, HashSet::is_empty)
            })
            .collect();
        unstarted.sort_unstable();

        for idx in unstarted {
            let Some(&(offset, length)) = chunk_meta.get(&idx) else {
                continue;
            };
            let Some(pids) = available.get(&idx) else {
                continue;
            };
            let best_pid = pids
                .iter()
                .filter(|pid| {
                    let cap = prov_caps.get(*pid).copied().unwrap_or(4);
                    let active = recv_pool.active_for(pid);
                    let r_cnt = retries.get(&(idx, (*pid).clone())).copied().unwrap_or(0);
                    let bp_cnt = bp_retries.get(&(idx, (*pid).clone())).copied().unwrap_or(0);
                    let nf_cnt = not_found_after_done
                        .get(&(idx, (*pid).clone()))
                        .copied()
                        .unwrap_or(0);
                    let backed_off = backoff_until
                        .get(&(idx, (*pid).clone()))
                        .is_some_and(|t| now < *t);
                    active < cap
                        && r_cnt < MAX_CHUNK_RETRIES_PER_PROVIDER
                        && bp_cnt < MAX_BP_RETRIES_PER_PROVIDER
                        && nf_cnt < MAX_NOT_FOUND_AFTER_DONE
                        && !backed_off
                })
                .max_by(|a, b| {
                    let sa = prov_perf
                        .get(*a)
                        .filter(|p| p.chunks_ok > 0)
                        .map(|p| p.ewma_mbps)
                        .unwrap_or(1_000.0);
                    let sb = prov_perf
                        .get(*b)
                        .filter(|p| p.chunks_ok > 0)
                        .map(|p| p.ewma_mbps)
                        .unwrap_or(1_000.0);
                    sa.total_cmp(&sb)
                })
                .cloned();

            let Some(pid) = best_pid else {
                continue;
            };
            let cap = prov_caps.get(&pid).copied().unwrap_or(4);
            let Some(lane_guard) = recv_pool.try_acquire(&pid, cap) else {
                if recv_pool.available_lanes() == 0 {
                    break;
                }
                continue;
            };

            let tok = chunk_cancels
                .entry(idx)
                .or_insert_with(CancellationToken::new)
                .clone();
            in_flight.entry(idx).or_default().insert(pid.clone());
            total_in_flight += 1;
            active_lanes_peak = active_lanes_peak.max(total_in_flight);

            let f = Arc::clone(&fetcher);
            let tid_c = tid.clone();
            let tx = done_tx.clone();
            let _ = offset;
            tokio::spawn(async move {
                let _guard = lane_guard;
                let res = f
                    .fetch_chunk_from_provider(
                        &tid_c,
                        idx,
                        length,
                        &pid,
                        2_000,
                        Duration::from_secs(60),
                        tok,
                    )
                    .await;
                let _ = tx.send(DynamicFetchDone {
                    chunk_index: idx,
                    provider_id: pid,
                    was_hedged: false,
                    res,
                });
            });
        }

        // 1b. Hedged tail-racing on mirrored chunks whenever spare lanes exist
        if recv_pool.available_lanes() > 0 {
            let raceable: Vec<(u32, String)> = in_flight
                .iter()
                .filter_map(|(&idx, running)| {
                    if completed.contains(&idx) || running.len() != 1 {
                        return None;
                    }
                    let pids = available.get(&idx)?;
                    let alt = pids.iter().find(|pid| {
                        !running.contains(*pid)
                            && recv_pool.active_for(pid)
                                < prov_caps.get(*pid).copied().unwrap_or(4)
                            && retries.get(&(idx, (*pid).clone())).copied().unwrap_or(0)
                                < MAX_CHUNK_RETRIES_PER_PROVIDER
                            && bp_retries.get(&(idx, (*pid).clone())).copied().unwrap_or(0)
                                < MAX_BP_RETRIES_PER_PROVIDER
                            && not_found_after_done
                                .get(&(idx, (*pid).clone()))
                                .copied()
                                .unwrap_or(0)
                                < MAX_NOT_FOUND_AFTER_DONE
                            && !backoff_until
                                .get(&(idx, (*pid).clone()))
                                .is_some_and(|t| now < *t)
                    })?;
                    Some((idx, alt.clone()))
                })
                .collect();

            for (idx, pid) in raceable {
                let Some(&(_, length)) = chunk_meta.get(&idx) else {
                    continue;
                };
                let cap = prov_caps.get(&pid).copied().unwrap_or(4);
                let Some(lane_guard) = recv_pool.try_acquire(&pid, cap) else {
                    if recv_pool.available_lanes() == 0 {
                        break;
                    }
                    continue;
                };
                let tok = chunk_cancels
                    .entry(idx)
                    .or_insert_with(CancellationToken::new)
                    .clone();
                in_flight.entry(idx).or_default().insert(pid.clone());
                total_in_flight += 1;
                active_lanes_peak = active_lanes_peak.max(total_in_flight);

                let f = Arc::clone(&fetcher);
                let tid_c = tid.clone();
                let tx = done_tx.clone();
                tokio::spawn(async move {
                    let _guard = lane_guard;
                    let res = f
                        .fetch_chunk_from_provider(
                            &tid_c,
                            idx,
                            length,
                            &pid,
                            2_000,
                            Duration::from_secs(60),
                            tok,
                        )
                        .await;
                    let _ = tx.send(DynamicFetchDone {
                        chunk_index: idx,
                        provider_id: pid,
                        was_hedged: true,
                        res,
                    });
                });
            }
        }

        // Check if any missing chunk became permanently unrecoverable after uploader finished
        if uploader_done && total_in_flight == 0 {
            let mut unrecoverable = false;
            for idx in 0..(total_chunks as u32) {
                if completed.contains(&idx) {
                    continue;
                }
                let has_live = available.get(&idx).is_some_and(|pids| {
                    pids.iter().any(|p| {
                        retries.get(&(idx, p.clone())).copied().unwrap_or(0)
                            < MAX_CHUNK_RETRIES_PER_PROVIDER
                            && bp_retries.get(&(idx, p.clone())).copied().unwrap_or(0)
                                < MAX_BP_RETRIES_PER_PROVIDER
                            && not_found_after_done
                                .get(&(idx, p.clone()))
                                .copied()
                                .unwrap_or(0)
                                < MAX_NOT_FOUND_AFTER_DONE
                    })
                });
                if !has_live {
                    unrecoverable = true;
                    break;
                }
            }
            if unrecoverable {
                fatal_error = Some(format!(
                    "dynamic relay-v2 incomplete after uploader finished ({}/{} chunks)",
                    completed.len(),
                    total_chunks
                ));
                break;
            }
        }

        if last_activity.elapsed() > stall_timeout {
            fatal_error = Some(format!(
                "dynamic relay-v2 stalled for >{}s ({}/{} chunks)",
                stall_timeout.as_secs(),
                completed.len(),
                total_chunks
            ));
            break;
        }

        // 2. Wait for next chunk completion, chunks-ready poll, or short backoff timer
        tokio::select! {
            Some(ev) = done_rx.recv() => {
                total_in_flight = total_in_flight.saturating_sub(1);
                if let Some(set) = in_flight.get_mut(&ev.chunk_index) {
                    set.remove(&ev.provider_id);
                }

                match ev.res {
                    Ok((bytes, elapsed)) => {
                        let len = bytes.len() as u64;
                        prov_perf
                            .entry(ev.provider_id.clone())
                            .or_default()
                            .record_ok(len, elapsed.as_millis() as u64);
                        if let Some(tok) = chunk_cancels.remove(&ev.chunk_index) {
                            tok.cancel();
                        }
                        if completed.insert(ev.chunk_index) {
                            if ev.was_hedged {
                                hedged_wins += 1;
                            }
                            let Some(&(offset, _)) = chunk_meta.get(&ev.chunk_index) else {
                                continue;
                            };
                            if let Err(e) = staging.write_at(offset, &bytes) {
                                fatal_error = Some(format!("staging write failed: {e}"));
                                break;
                            }
                            if let Err(e) = staging.mark_chunk_completed(
                                &format!("r2_c{}", ev.chunk_index),
                                CompletedChunkMeta {
                                    offset,
                                    length: len,
                                    provider_id: ev.provider_id.clone(),
                                    sha256: None,
                                    blake3: None,
                                },
                            ) {
                                fatal_error = Some(format!("staging checkpoint failed: {e}"));
                                break;
                            }
                            providers_used.insert(
                                format!("r2_c{}", ev.chunk_index),
                                ev.provider_id.clone(),
                            );
                            bytes_transferred += len;
                            last_activity = Instant::now();
                            if let Some(ref cb) = on_progress {
                                cb(&tid, bytes_transferred);
                            }
                            if let Some(pids) = available.get(&ev.chunk_index) {
                                fetcher.evict_chunk_from_providers(&tid, ev.chunk_index, pids.clone());
                            }
                            pending_cp_acks.push(ev.chunk_index);
                            if pending_cp_acks.len() >= 8
                                || last_ack_flush.elapsed() >= Duration::from_millis(1500)
                                || completed.len() >= total_chunks
                            {
                                let ack_batch = std::mem::take(&mut pending_cp_acks);
                                last_ack_flush = Instant::now();
                                let ack_ctrl = Arc::clone(&control);
                                let ack_tid = tid.clone();
                                tokio::spawn(async move {
                                    let _ = ack_ctrl
                                        .post_relay_v2_chunks_acked(&ack_tid, &ack_batch)
                                        .await;
                                });
                            }
                        }
                    }
                    Err(ChunkFetchError::Cancelled) => {}
                    Err(ChunkFetchError::Network(ref msg)) if msg.starts_with("backpressure:") => {
                        let bp = bp_retries
                            .entry((ev.chunk_index, ev.provider_id.clone()))
                            .or_insert(0);
                        *bp += 1;
                        let wait_ms = (200u64 * u64::from(*bp)).min(1_200);
                        backoff_until.insert(
                            (ev.chunk_index, ev.provider_id.clone()),
                            Instant::now() + Duration::from_millis(wait_ms),
                        );
                        last_activity = Instant::now();
                        tracing::debug!(
                            transfer_id = %tid,
                            chunk_index = ev.chunk_index,
                            provider = %ev.provider_id,
                            bp_attempt = *bp,
                            error = %msg,
                            "dynamic relay-v2 provider backpressure; retrying"
                        );
                    }
                    Err(ChunkFetchError::Network(ref msg)) if msg.starts_with("not_found:") => {
                        if uploader_done {
                            let nf = not_found_after_done
                                .entry((ev.chunk_index, ev.provider_id.clone()))
                                .or_insert(0);
                            *nf += 1;
                            let wait_secs = (2u64 * u64::from(*nf)).min(10);
                            backoff_until.insert(
                                (ev.chunk_index, ev.provider_id.clone()),
                                Instant::now() + Duration::from_secs(wait_secs),
                            );
                        } else {
                            backoff_until.insert(
                                (ev.chunk_index, ev.provider_id.clone()),
                                Instant::now() + Duration::from_millis(500),
                            );
                        }
                        tracing::debug!(
                            transfer_id = %tid,
                            chunk_index = ev.chunk_index,
                            provider = %ev.provider_id,
                            uploader_done,
                            error = %msg,
                            "dynamic relay-v2 chunk not found on provider"
                        );
                    }
                    Err(err) => {
                        prov_perf.entry(ev.provider_id.clone()).or_default().chunks_failed += 1;
                        let r = retries.entry((ev.chunk_index, ev.provider_id.clone())).or_insert(0);
                        *r += 1;
                        // Capped exponential backoff (1s, 2s, 4s, 8s, 16s, 30s) so transient
                        // downlink congestion drains instead of hammering the same relay.
                        let wait_secs = (1u64 << (*r - 1).min(4)).min(30);
                        backoff_until.insert(
                            (ev.chunk_index, ev.provider_id.clone()),
                            Instant::now() + Duration::from_secs(wait_secs),
                        );
                        tracing::debug!(
                            transfer_id = %tid,
                            chunk_index = ev.chunk_index,
                            provider = %ev.provider_id,
                            attempt = *r,
                            wait_secs,
                            error = %err,
                            "dynamic relay-v2 chunk fetch failed; backing off"
                        );
                    }
                }
            }
            _ = poll_tick.tick(), if !uploader_done => {
                match control.get_relay_v2_chunks_ready(&tid, cursor).await {
                    Ok(resp) => {
                        consec_poll_errors = 0;
                        cursor = resp.cursor;
                        uploader_done = resp.uploader_done;
                        for rc in resp.chunks {
                            if completed.contains(&rc.chunk_index) {
                                // Late tail mirror arrived after chunk already committed: evict immediately
                                fetcher.evict_chunk_from_providers(
                                    &tid,
                                    rc.chunk_index,
                                    vec![rc.provider_id],
                                );
                                continue;
                            }
                            let entry = available.entry(rc.chunk_index).or_default();
                            if !entry.contains(&rc.provider_id) {
                                entry.push(rc.provider_id);
                                last_activity = Instant::now();
                            }
                        }
                        if resp.status == "failed" {
                            fatal_error = Some("relay-v2 session failed on control plane".into());
                            break;
                        }
                    }
                    Err(err) => {
                        consec_poll_errors += 1;
                        tracing::debug!(transfer_id = %tid, consec_poll_errors, error = %err, "get_relay_v2_chunks_ready failed");
                        if consec_poll_errors >= 40 {
                            fatal_error = Some(format!("lost chunks-ready stream: {err}"));
                            break;
                        }
                    }
                }
            }
            _ = tokio::time::sleep(Duration::from_millis(120)), if uploader_done => {}
        }
    }

    // Cancel any leftover hedged fetches and drain them cleanly
    for (_, tok) in chunk_cancels.drain() {
        tok.cancel();
    }
    drop(done_tx);
    while done_rx.recv().await.is_some() {}

    // Always fire full-transfer DELETE across every provider in the session on exit (BOTH
    // success and failure/abort!) so late tail mirrors or abandoned sessions never leave
    // orphaned chunks occupying 1H1G VPS RAM/spill for an hour.
    fetcher.evict_transfer_background(&tid);

    let success = fatal_error.is_none() && completed.len() == total_chunks;
    let provider_rates_mbps: HashMap<String, f64> = prov_perf
        .iter()
        .map(|(pid, p)| (pid.clone(), p.avg_mbps()))
        .collect();
    let provider_stats: HashMap<String, RelayV2ProviderStat> = prov_perf
        .iter()
        .filter(|(_, p)| p.chunks_ok > 0 || p.chunks_failed > 0)
        .map(|(pid, p)| (pid.clone(), p.to_stat()))
        .collect();

    let providers_failed: Vec<String> = prov_perf
        .iter()
        .filter(|(_, p)| p.chunks_failed > 0 && p.chunks_ok == 0)
        .map(|(pid, _)| pid.clone())
        .collect();

    let outcome = EngineJobOutcome {
        job_id: tid,
        success,
        bytes_transferred,
        duration: started.elapsed(),
        providers_used,
        providers_failed,
        hedged_wins,
        split_wins: 0,
        reassigned_chunks: 0,
        active_lanes_peak,
        provider_rates_mbps,
        error: fatal_error,
    };

    Some(
        finalize_and_report_v2_session(
            sess,
            volume_target,
            staging,
            claim,
            outcome,
            provider_stats,
            &control,
            &fetcher,
        )
        .await,
    )
}

/// [`execute_relay_v2_batch`] with a per-chunk progress callback (desktop fetch UI).
pub async fn execute_relay_v2_batch_with_progress(
    sessions: Vec<RelayV2PendingSession>,
    control: Arc<ControlClient>,
    fetcher: Arc<RelayV2ChunkFetcher>,
    cfg: &ConsumerRuntimeConfig,
    on_progress: Option<RelayV2ReceiveProgress>,
) -> anyhow::Result<Vec<PlanExecutionResult>> {
    execute_relay_v2_batch_shared(sessions, control, fetcher, cfg, None, on_progress).await
}

/// Same as [`execute_relay_v2_batch_with_progress`], sharing a machine-wide [`RelayV2RecvPool`]
/// across all concurrent sessions in the same consumer daemon.
pub async fn execute_relay_v2_batch_shared(
    sessions: Vec<RelayV2PendingSession>,
    control: Arc<ControlClient>,
    fetcher: Arc<RelayV2ChunkFetcher>,
    cfg: &ConsumerRuntimeConfig,
    shared_recv_pool: Option<Arc<RelayV2RecvPool>>,
    on_progress: Option<RelayV2ReceiveProgress>,
) -> anyhow::Result<Vec<PlanExecutionResult>> {
    if sessions.is_empty() {
        return Ok(Vec::new());
    }

    let mut dynamic_sessions = Vec::new();
    let mut static_sessions = Vec::new();
    for sess in sessions {
        if sess.dynamic_routing {
            dynamic_sessions.push(sess);
        } else {
            static_sessions.push(sess);
        }
    }

    let mut results = Vec::new();

    // 1. Run all dynamically-routed sessions concurrently sharing ONE machine-wide RelayV2RecvPool
    if !dynamic_sessions.is_empty() {
        let recv_pool = shared_recv_pool.unwrap_or_else(|| {
            let cap = if cfg.scheduler_cfg.max_global_lanes == 0 {
                DEFAULT_RECV_GLOBAL_LANES
            } else {
                cfg.scheduler_cfg.max_global_lanes
            };
            RelayV2RecvPool::new(cap)
        });
        let mut handles = Vec::with_capacity(dynamic_sessions.len());
        for sess in dynamic_sessions {
            let ctrl = Arc::clone(&control);
            let f = Arc::clone(&fetcher);
            let c = cfg.clone();
            let pool = Arc::clone(&recv_pool);
            let prog = on_progress.clone();
            handles.push(tokio::spawn(async move {
                execute_dynamic_relay_v2_session(sess, ctrl, f, c, pool, prog).await
            }));
        }
        for h in handles {
            if let Ok(Some(res)) = h.await {
                results.push(res);
            }
        }
    }

    if static_sessions.is_empty() {
        return Ok(results);
    }

    struct PreparedV2 {
        session: RelayV2PendingSession,
        volume_target: Option<VolumePlacementTarget>,
        staging: Arc<StagingFile>,
        claim: StagingClaim,
    }

    let mut prepared = Vec::with_capacity(static_sessions.len());
    let mut jobs = Vec::with_capacity(static_sessions.len());

    for sess in static_sessions {
        let volume_target = resolve_v2_volume_target(&sess, cfg);
        let staging_dir = volume_target
            .as_ref()
            .map(|v| v.staging_dir.clone())
            .unwrap_or_else(|| cfg.output_dir.clone());

        // One bad session must not abort the whole batch (and leave every other
        // claimed session un-completed until its lease expires).
        let claim = StagingClaim::acquire(&staging_dir, &sess.content_hash, &sess.transfer_id);
        let staging = match StagingFile::open_or_resume(
            claim.dir(),
            &sess.transfer_id,
            &sess.content_hash,
            sess.size_bytes,
            DEFAULT_CHECKPOINT_FLUSH_INTERVAL,
        ) {
            Ok(st) => Arc::new(st),
            Err(err) => {
                report_failed_before_start(&control, &sess.transfer_id, format!("staging open failed: {err}"))
                    .await;
                continue;
            }
        };
        fetcher.register_session(&sess);

        let providers: Vec<ProviderConfig> = sess
            .providers
            .iter()
            .map(|p| ProviderConfig {
                provider_id: p.provider_id.clone(),
                parallelism_cap: p.parallelism_cap,
            })
            .collect();

        let chunks: Vec<WorkChunk> = sess
            .chunk_routes
            .iter()
            .map(|r| WorkChunk {
                chunk_id: format!("r2_c{}", r.chunk_index),
                ordinal: r.chunk_index as usize,
                offset: r.offset,
                length: r.length,
                primary_provider: r
                    .provider_ids
                    .first()
                    .cloned()
                    .unwrap_or_default(),
                allowed_providers: r.provider_ids.clone(),
                expected_sha256: None,
                expected_blake3: None,
            })
            .collect();

        let st_cb = Arc::clone(&staging);
        let fetcher_cb = Arc::clone(&fetcher);
        let tid_cb = sess.transfer_id.clone();
        let progress_cb = on_progress.clone();
        let received = Arc::new(std::sync::atomic::AtomicU64::new(0));

        jobs.push(EngineFileJob {
            job_id: sess.transfer_id.clone(),
            total_bytes: sess.size_bytes,
            is_fast_lane: sess.is_micro_bundle
                || sess.size_bytes <= fognas_scheduler::racer::FAST_LANE_MAX_BYTES,
            providers,
            chunks,
            on_commit: Arc::new(move |evt| {
                st_cb
                    .write_at(evt.offset, &evt.bytes)
                    .map_err(|e| e.to_string())?;
                st_cb
                    .mark_chunk_completed(
                        &evt.chunk_id,
                        CompletedChunkMeta {
                            offset: evt.offset,
                            length: evt.bytes.len() as u64,
                            provider_id: evt.provider_id,
                            sha256: None,
                            blake3: None,
                        },
                    )
                    .map_err(|e| e.to_string())?;
                if let Some(idx_s) = evt.chunk_id.strip_prefix("r2_c") {
                    if let Ok(idx) = idx_s.parse::<u32>() {
                        fetcher_cb.evict_chunk_background(&tid_cb, idx);
                    }
                }
                if let Some(cb) = &progress_cb {
                    let len = evt.bytes.len() as u64;
                    let total = received.fetch_add(len, std::sync::atomic::Ordering::Relaxed) + len;
                    cb(&tid_cb, total);
                }
                Ok(())
            }),
        });

        prepared.push(PreparedV2 {
            session: sess,
            volume_target,
            staging,
            claim,
        });
    }

    let mut static_sched_cfg = cfg.scheduler_cfg.clone();
    if static_sched_cfg.max_global_lanes == 0 {
        static_sched_cfg.max_global_lanes = 256;
        static_sched_cfg.initial_global_lanes = 64;
        static_sched_cfg.min_global_lanes = 16;
    }
    let engine = GlobalTransferEngine::new(static_sched_cfg);
    let outcomes = engine.run_jobs(jobs, Arc::clone(&fetcher)).await;

    for (prep, outcome) in prepared.into_iter().zip(outcomes.into_iter()) {
        let prov_stats: HashMap<String, RelayV2ProviderStat> = outcome
            .provider_rates_mbps
            .iter()
            .filter(|(_, &mbps)| mbps > 0.0)
            .map(|(pid, &mbps)| {
                (
                    pid.clone(),
                    RelayV2ProviderStat {
                        mbps,
                        chunks_ok: 1,
                        chunks_failed: 0,
                    },
                )
            })
            .collect();
        results.push(
            finalize_and_report_v2_session(
                prep.session,
                prep.volume_target,
                prep.staging,
                prep.claim,
                outcome,
                prov_stats,
                &control,
                &fetcher,
            )
            .await,
        );
    }

    Ok(results)
}

const COMPLETE_REPORT_ATTEMPTS: u32 = 5;

/// Deliver the terminal report with backoff. A dropped report leaves the file on
/// the NAS but unrecorded in `file_landings`, and the uploader never learns it landed.
/// The control plane keeps the first terminal report, so retries are idempotent.
async fn report_completion(control: &ControlClient, transfer_id: &str, req: &RelayV2CompleteRequest) {
    let mut delay = Duration::from_secs(1);
    for attempt in 1..=COMPLETE_REPORT_ATTEMPTS {
        match control.complete_relay_v2(transfer_id, req).await {
            Ok(()) => return,
            Err(err) if attempt == COMPLETE_REPORT_ATTEMPTS => {
                tracing::error!(%transfer_id, success = req.success, error = %err, "relay_v2 completion report lost after retries");
            }
            Err(err) => {
                tracing::warn!(%transfer_id, attempt, error = %err, "relay_v2 completion report failed; retrying");
                tokio::time::sleep(delay).await;
                delay = (delay * 2).min(Duration::from_secs(16));
            }
        }
    }
}

async fn report_failed_before_start(control: &ControlClient, transfer_id: &str, error: String) {
    tracing::warn!(%transfer_id, %error, "relay_v2 session could not start");
    report_completion(
        control,
        transfer_id,
        &RelayV2CompleteRequest {
            success: false,
            landed_path: None,
            unpacked_files: Vec::new(),
            unpacked_entries: Vec::new(),
            bytes_transferred: 0,
            duration_ms: 0,
            avg_mbps: 0.0,
            error: Some(error),
            provider_stats: HashMap::new(),
        },
    )
    .await;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn concurrent_sessions_for_same_content_stage_separately() {
        let tmp = tempfile::tempdir().unwrap();
        let hash = format!("sha256:{}", "ab".repeat(32));
        let first = StagingClaim::acquire(tmp.path(), &hash, "r2_first");
        let mut second = StagingClaim::acquire(tmp.path(), &hash, "r2/second");
        assert_eq!(first.dir(), tmp.path());
        let dup = second.dir().to_path_buf();
        assert!(dup.starts_with(tmp.path().join(DUP_STAGING_DIRNAME)));
        assert_ne!(dup, tmp.path());

        // The duplicate's verified file moves to the shared location; its private dir goes away.
        std::fs::create_dir_all(&dup).unwrap();
        std::fs::write(dup.join("x.bin"), b"data").unwrap();
        std::fs::write(dup.join("x.bin.part"), b"").unwrap();
        let landed = second.settle(dup.join("x.bin"));
        assert_eq!(landed, tmp.path().join("x.bin"));
        drop(second);
        assert!(landed.is_file());
        assert!(!dup.exists());

        // Once the owner is done, the next session for that content uses the shared name again.
        drop(first);
        let again = StagingClaim::acquire(tmp.path(), &hash, "r2_third");
        assert_eq!(again.dir(), tmp.path());
    }

    #[test]
    fn reverse_relay_endpoint_matches_python_policy() {
        let origin = "https://v.fogidc.com";
        assert!(is_reverse_relay_endpoint(
            "https://v.fogidc.com/r/fs-hk-lite-lv4/agent/v2/relay/r2_ab/chunks/3",
            origin
        ));
        for bad in [
            "https://v.fogidc.com.evil.io/r/fs-a/agent/v2/relay/x/chunks/0",
            "https://v.fogidc.com/r/fs-a/agent/v2/relay/x/chunks/0?x=1",
            "https://v.fogidc.com/r/fs-a/agent/v2/relay/../chunks/0",
            "https://v.fogidc.com/r/fs-a/agent/v2/relay/%2e%2e/chunks/0",
            "https://v.fogidc.com/r/Fs-A/agent/v2/relay/x/chunks/0",
            "https://v.fogidc.com/r/fs-a/other/v2/relay/x/chunks/0",
            "https://v.fogidc.com/r/fs-a/agent/",
            "https://203.0.113.7:18444/agent/v2/relay/x/chunks/0",
        ] {
            assert!(!is_reverse_relay_endpoint(bad, origin), "{bad}");
        }
    }

    #[test]
    fn pinned_fetcher_requires_existing_ca_and_validates_origin() {
        assert!(RelayV2ChunkFetcher::new(Some(Path::new("/nonexistent/ca.pem")), 5_000, Duration::from_secs(5)).is_err());
        let f = RelayV2ChunkFetcher::new(None, 5_000, Duration::from_secs(5)).unwrap();
        assert!(f.with_reverse_relay_origin(Some("http://v.fogidc.com")).is_err());
        let f = RelayV2ChunkFetcher::new(None, 5_000, Duration::from_secs(5))
            .unwrap()
            .with_reverse_relay_origin(Some("https://v.fogidc.com/"))
            .unwrap();
        assert_eq!(f.reverse_relay_origin.as_deref(), Some("https://v.fogidc.com"));
        assert!(f.public_http.is_some());
    }

    #[test]
    fn shared_recv_pool_bounds_global_and_per_provider_lanes_with_raii_drop() {
        let pool = RelayV2RecvPool::new(3);
        let g1 = pool.try_acquire("p1", 2).unwrap();
        let g2 = pool.try_acquire("p1", 2).unwrap();
        // Per-provider cap (2) blocks a 3rd permit on p1 even though global cap is 3
        assert!(pool.try_acquire("p1", 2).is_none());
        // Different provider p2 can take the 3rd global lane
        let g3 = pool.try_acquire("p2", 2).unwrap();
        // Global cap (3) now blocks p3
        assert!(pool.try_acquire("p3", 2).is_none());
        assert_eq!(pool.active_for("p1"), 2);
        assert_eq!(pool.active_for("p2"), 1);
        drop(g1);
        drop(g3);
        assert_eq!(pool.active_for("p1"), 1);
        assert_eq!(pool.active_for("p2"), 0);
        assert!(pool.try_acquire("p1", 2).is_some());
        drop(g2);
        assert_eq!(pool.active_for("p1"), 0);

        // Runtime cap shrink & grow via set_limits
        pool.set_cap(1);
        assert_eq!(pool.cap(), 1);
        let g4 = pool.try_acquire("p1", 4).unwrap();
        assert!(pool.try_acquire("p2", 4).is_none());
        pool.set_cap(2);
        let g5 = pool.try_acquire("p2", 4).unwrap();
        assert_eq!(pool.active_total(), 2);
        drop(g4);
        drop(g5);
        assert_eq!(pool.active_total(), 0);
    }
}
