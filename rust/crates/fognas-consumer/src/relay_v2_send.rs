//! relay-v2 sender: push one local file's micro-chunks into the relay providers named by an
//! init (desktop upload) or fetch-start (storage device -> requesting device) response.
//!
//! Supports two modes:
//! - Dynamic work-stealing (`init.dynamic_routing == true`): a shared chunk queue feeds
//!   per-provider adaptive workers that steer traffic onto the fastest healthy VPS relays in
//!   real time, throttle/cool down slow or failing relays, re-queue chunks on backpressure/errors,
//!   and announce ready `(chunk_index, provider_id)` pairs to the control plane in micro-batches.
//! - Static striping (`init.dynamic_routing == false`): backward-compatible fixed chunk routes.
//!
//! Shared by the desktop sidecar uploader and the NAS consumer's fetch sender. Returns once every
//! chunk sits in at least one provider; delivery is confirmed by the receiver's completion report.

use std::collections::{HashMap, HashSet, VecDeque};
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::PathBuf;
use std::pin::Pin;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::task::{Context, Poll};
use std::time::{Duration, Instant};

use bytes::Bytes;
use fognas_proto::hash::DualHasher;
use fognas_proto::schema::{
    RelayV2ChunkRoute, RelayV2ChunksReadyRequest, RelayV2InitResponse, RelayV2ProviderStat,
    RelayV2ReadyChunk,
};
use futures_util::Stream;
use reqwest::{Body, Client, StatusCode};
use tokio::sync::{mpsc, Notify};

use crate::control::ControlClient;

/// Picks the HTTP client for a provider URL (pinned provider CA vs public reverse-relay origin).
pub type ClientFor = Arc<dyn Fn(&str) -> Client + Send + Sync>;
/// Called after each chunk is stored: (bytes pushed so far, average Mbit/s).
pub type PushProgress = Arc<dyn Fn(u64, f64) + Send + Sync>;

const RELAY_PUT_MAX_ATTEMPTS: u32 = 20;
const DYNAMIC_CHUNK_MAX_ERROR_ATTEMPTS: u32 = 20;
/// Consecutive PUT failures after which a provider is dropped from this transfer, provided
/// another provider is currently healthy (a dead VPS otherwise keeps burning chunk attempts
/// every cooldown).
const PROVIDER_RETIRE_CONSECUTIVE_FAILURES: u32 = 4;
const DYNAMIC_CHUNK_MAX_BACKPRESSURE_REQUEUES: u32 = 80;
const READY_REPORT_MAX_ATTEMPTS: u32 = 10;
const PUT_STALL_TIMEOUT_SECS: u64 = 30;
const PUT_RESPONSE_GRACE_SECS: u64 = 45;
const PUT_HARD_CEILING_SECS: u64 = 300;
const PUT_STREAM_SLICE_BYTES: usize = 64 * 1024;
const DEFAULT_SEND_GLOBAL_LANES: usize = 16;

/// Machine-wide shared upload pool: bounds total concurrent chunk PUTs across ALL files
/// running inside one sender process, supporting runtime `set_cap()` changes via D8 `set_limits`.
pub struct RelayV2SendPool {
    cap: AtomicUsize,
    active: Mutex<usize>,
    notify: Notify,
}

pub struct SendLaneGuard {
    pool: Arc<RelayV2SendPool>,
}

impl Drop for SendLaneGuard {
    fn drop(&mut self) {
        {
            let mut active = self.pool.active.lock().unwrap();
            *active = active.saturating_sub(1);
        }
        self.pool.notify.notify_one();
    }
}

impl RelayV2SendPool {
    pub fn new(max_lanes: usize) -> Arc<Self> {
        Arc::new(Self {
            cap: AtomicUsize::new(max_lanes.max(1)),
            active: Mutex::new(0),
            notify: Notify::new(),
        })
    }

    pub fn set_cap(&self, max_lanes: usize) {
        self.cap.store(max_lanes.max(1), Ordering::Release);
        self.notify.notify_waiters();
    }

    pub fn cap(&self) -> usize {
        self.cap.load(Ordering::Acquire)
    }

    pub fn active_total(&self) -> usize {
        *self.active.lock().unwrap()
    }

    pub async fn acquire(self: &Arc<Self>) -> SendLaneGuard {
        loop {
            let notified = self.notify.notified();
            tokio::pin!(notified);
            notified.as_mut().enable();
            {
                let mut active = self.active.lock().unwrap();
                if *active < self.cap() {
                    *active += 1;
                    return SendLaneGuard {
                        pool: Arc::clone(self),
                    };
                }
            }
            notified.await;
        }
    }
}

/// Streams a chunk in 64 KiB slices while stamping `last_progress_ms` on every slice read by
/// hyper, enabling true stall detection ("zero bytes sent for 30s") instead of a fixed
/// minimum-speed deadline that falsely kills healthy slow streams under load.
struct StallTrackBodyStream {
    data: Bytes,
    offset: usize,
    started: Instant,
    last_progress_ms: Arc<AtomicU64>,
    finished: Arc<AtomicBool>,
}

impl Stream for StallTrackBodyStream {
    type Item = Result<Bytes, std::io::Error>;

    fn poll_next(mut self: Pin<&mut Self>, _cx: &mut Context<'_>) -> Poll<Option<Self::Item>> {
        if self.offset >= self.data.len() {
            self.finished.store(true, Ordering::Relaxed);
            return Poll::Ready(None);
        }
        let end = (self.offset + PUT_STREAM_SLICE_BYTES).min(self.data.len());
        let slice = self.data.slice(self.offset..end);
        self.offset = end;
        let elapsed_ms = self.started.elapsed().as_millis() as u64;
        self.last_progress_ms.store(elapsed_ms, Ordering::Relaxed);
        if self.offset >= self.data.len() {
            self.finished.store(true, Ordering::Relaxed);
        }
        Poll::Ready(Some(Ok(slice)))
    }
}

enum PutOutcome {
    Ok,
    Backpressure(String),
    Error(String),
}

async fn send_put_with_stall_watchdog(
    http: &Client,
    url: &str,
    put_tok: &str,
    sha256: &str,
    blake3: &str,
    chunk_ttl_secs: Option<u64>,
    data: Bytes,
) -> PutOutcome {
    let total_len = data.len() as u64;
    let started = Instant::now();
    let last_progress_ms = Arc::new(AtomicU64::new(0));
    let finished = Arc::new(AtomicBool::new(false));
    let stream = StallTrackBodyStream {
        data,
        offset: 0,
        started,
        last_progress_ms: Arc::clone(&last_progress_ms),
        finished: Arc::clone(&finished),
    };

    let mut req = http
        .put(url)
        .bearer_auth(put_tok)
        .timeout(Duration::from_secs(PUT_HARD_CEILING_SECS))
        .header(reqwest::header::CONTENT_LENGTH, total_len)
        .header("X-Chunk-SHA256", sha256)
        .header("X-FogNAS-Blake3", blake3);
    if let Some(ttl) = chunk_ttl_secs {
        req = req.header("X-Relay-TTL-Seconds", ttl.to_string());
    }
    let send_fut = req.body(Body::wrap_stream(stream)).send();
    tokio::pin!(send_fut);

    let mut tick = tokio::time::interval(Duration::from_secs(2));
    tick.tick().await;
    let mut finished_at_ms: Option<u64> = None;

    loop {
        tokio::select! {
            res = &mut send_fut => {
                return match res {
                    Ok(r) if r.status().is_success() => PutOutcome::Ok,
                    Ok(r) if is_relay_backpressure(r.status()) => {
                        PutOutcome::Backpressure(format!("HTTP {}", r.status()))
                    }
                    Ok(r) => PutOutcome::Error(format!("HTTP {}", r.status())),
                    Err(e) => PutOutcome::Error(e.to_string()),
                };
            }
            _ = tick.tick() => {
                let now_ms = started.elapsed().as_millis() as u64;
                if now_ms >= PUT_HARD_CEILING_SECS * 1000 {
                    return PutOutcome::Error("relay-v2 PUT exceeded hard ceiling (300s)".into());
                }
                if finished.load(Ordering::Relaxed) {
                    let f_ms = *finished_at_ms.get_or_insert(now_ms);
                    if now_ms.saturating_sub(f_ms) >= PUT_RESPONSE_GRACE_SECS * 1000 {
                        return PutOutcome::Error("relay-v2 PUT response stalled after upload (45s)".into());
                    }
                } else {
                    let last = last_progress_ms.load(Ordering::Relaxed);
                    if now_ms.saturating_sub(last) >= PUT_STALL_TIMEOUT_SECS * 1000 {
                        return PutOutcome::Error("relay-v2 PUT stalled with zero bytes sent (30s)".into());
                    }
                }
            }
        }
    }
}

/// A full provider (503/507/429) is backpressure from a slow receiver, worth waiting out.
pub fn is_relay_backpressure(status: StatusCode) -> bool {
    matches!(
        status,
        StatusCode::SERVICE_UNAVAILABLE | StatusCode::INSUFFICIENT_STORAGE | StatusCode::TOO_MANY_REQUESTS
    )
}

/// Push every chunk route of `init` from `file_path` (bounded by `chunk_concurrency`).
/// When `init.dynamic_routing` is enabled and `control` is supplied, uses true dynamic
/// work-stealing across all healthy providers and announces ready chunks to the control plane.
pub async fn push_relay_v2_file(
    init: &RelayV2InitResponse,
    file_path: PathBuf,
    client_for: ClientFor,
    chunk_concurrency: usize,
    on_progress: Option<PushProgress>,
    control: Option<Arc<ControlClient>>,
) -> anyhow::Result<()> {
    push_relay_v2_file_shared(init, file_path, client_for, chunk_concurrency, None, on_progress, control).await
}

/// Same as [`push_relay_v2_file`], sharing a machine-wide [`RelayV2SendPool`] across all
/// concurrent file uploads in the same process.
pub async fn push_relay_v2_file_shared(
    init: &RelayV2InitResponse,
    file_path: PathBuf,
    client_for: ClientFor,
    chunk_concurrency: usize,
    shared_pool: Option<Arc<RelayV2SendPool>>,
    on_progress: Option<PushProgress>,
    control: Option<Arc<ControlClient>>,
) -> anyhow::Result<()> {
    if init.dynamic_routing {
        if let Some(ctrl) = control {
            return push_relay_v2_dynamic(
                init,
                file_path,
                client_for,
                chunk_concurrency,
                shared_pool,
                on_progress,
                ctrl,
            )
            .await;
        }
    }
    push_relay_v2_static(init, file_path, client_for, chunk_concurrency, shared_pool, on_progress).await
}

#[derive(Debug, Default)]
struct ProviderPushPerf {
    ewma_mbps: f64,
    chunks_ok: u64,
    chunks_failed: u64,
    bytes_ok: u64,
    ms_ok: u64,
    in_flight: usize,
    consec_failures: u32,
    cooldown_until: Option<Instant>,
    backpressure_until: Option<Instant>,
    /// Takes no more chunks in this transfer.
    retired: bool,
}

impl ProviderPushPerf {
    fn is_paused(&self, now: Instant) -> bool {
        self.cooldown_until.is_some_and(|t| now < t)
            || self.backpressure_until.is_some_and(|t| now < t)
    }

    fn record_ok(&mut self, bytes: u64, elapsed_ms: u64) {
        let secs = (elapsed_ms.max(1) as f64) / 1000.0;
        let sample_mbps = (bytes as f64) * 8.0 / secs / 1_000_000.0;
        self.ewma_mbps = if self.chunks_ok == 0 {
            sample_mbps
        } else {
            0.65 * self.ewma_mbps + 0.35 * sample_mbps
        };
        self.chunks_ok += 1;
        self.bytes_ok += bytes;
        self.ms_ok += elapsed_ms.max(1);
        self.consec_failures = 0;
        self.cooldown_until = None;
        self.backpressure_until = None;
    }

    fn record_backpressure(&mut self, now: Instant) {
        self.backpressure_until = Some(now + Duration::from_millis(1500));
    }

    fn record_failure(&mut self, now: Instant) {
        self.chunks_failed += 1;
        self.consec_failures += 1;
        let secs = match self.consec_failures {
            1 => 2,
            2 => 10,
            _ => 25,
        };
        self.cooldown_until = Some(now + Duration::from_secs(secs));
    }

    fn to_stat(&self) -> RelayV2ProviderStat {
        let avg_mbps = if self.ms_ok > 0 && self.bytes_ok > 0 {
            let mbps = (self.bytes_ok as f64) * 8.0 / (self.ms_ok as f64 / 1000.0) / 1_000_000.0;
            (mbps * 100.0).round() / 100.0
        } else {
            (self.ewma_mbps * 100.0).round() / 100.0
        };
        RelayV2ProviderStat {
            mbps: avg_mbps,
            chunks_ok: self.chunks_ok,
            chunks_failed: self.chunks_failed,
        }
    }
}

struct DynamicPushState {
    main_queue: VecDeque<RelayV2ChunkRoute>,
    mirror_queue: VecDeque<(RelayV2ChunkRoute, String)>,
    completed_primary: HashSet<u32>,
    total_chunks: usize,
    error_attempts: HashMap<u32, u32>,
    bp_requeues: HashMap<u32, u32>,
    chunk_ready_at: HashMap<u32, Instant>,
    recent_provider_failures: Vec<(Instant, String)>,
    global_backoff_until: Option<Instant>,
    total_primary_in_flight: usize,
    fatal_error: Option<String>,
    providers: HashMap<String, ProviderPushPerf>,
    /// Primary chunks pushed to each provider; if that provider is retired mid-transfer
    /// (e.g. crash/reboot wiping its in-RAM relay cache), unacknowledged chunks are re-queued
    /// onto surviving healthy relays so the receiver never hits permanent 404s.
    pushed_by_provider: HashMap<String, Vec<RelayV2ChunkRoute>>,
    /// Chunk indices confirmed downloaded & staged by the receiver; never re-pushed on relay retirement.
    acked_by_receiver: HashSet<u32>,
}

enum PopDecision {
    Primary(RelayV2ChunkRoute),
    Mirror(RelayV2ChunkRoute),
    Wait(Duration),
    Done,
    Fatal(String),
}

impl DynamicPushState {
    /// Mark chunks already confirmed downloaded by the receiver and prune them from per-provider history.
    fn record_receiver_acks(&mut self, acked: &[u32]) {
        if acked.is_empty() {
            return;
        }
        let mut added = false;
        for &idx in acked {
            if self.acked_by_receiver.insert(idx) {
                added = true;
            }
        }
        if added {
            for routes in self.pushed_by_provider.values_mut() {
                routes.retain(|r| !self.acked_by_receiver.contains(&r.chunk_index));
            }
        }
    }

    /// Retire `pid` after repeated failures when some other provider is delivering right now.
    /// Never retires the last usable provider.
    fn maybe_retire(&mut self, pid: &str) -> bool {
        let failing = self
            .providers
            .get(pid)
            .is_some_and(|p| !p.retired && p.consec_failures >= PROVIDER_RETIRE_CONSECUTIVE_FAILURES);
        if !failing {
            return false;
        }
        let other_healthy = self
            .providers
            .iter()
            .any(|(id, p)| id != pid && !p.retired && p.chunks_ok > 0 && p.consec_failures == 0);
        if !other_healthy {
            return false;
        }
        if let Some(p) = self.providers.get_mut(pid) {
            p.retired = true;
        }
        if let Some(lost_routes) = self.pushed_by_provider.remove(pid) {
            for route in lost_routes {
                if self.acked_by_receiver.contains(&route.chunk_index) {
                    continue;
                }
                if self.completed_primary.remove(&route.chunk_index) {
                    self.chunk_ready_at.remove(&route.chunk_index);
                    self.main_queue.push_front(route);
                }
            }
        }
        true
    }

    fn max_ewma_mbps(&self) -> f64 {
        self.providers
            .values()
            .filter(|p| p.chunks_ok > 0 && !p.retired)
            .map(|p| p.ewma_mbps)
            .fold(0.0f64, f64::max)
    }

    fn healthy_fast_count(&self, now: Instant, max_ewma: f64) -> usize {
        self.providers
            .values()
            .filter(|p| {
                !p.retired
                    && !p.is_paused(now)
                    && (p.chunks_ok == 0 || max_ewma <= 0.0 || p.ewma_mbps >= max_ewma * 0.45)
            })
            .count()
    }

    fn is_slow(&self, pid: &str, max_ewma: f64) -> bool {
        let Some(p) = self.providers.get(pid) else {
            return false;
        };
        p.chunks_ok > 0 && max_ewma > 0.0 && p.ewma_mbps < max_ewma * 0.45
    }

    fn decide_work(&mut self, pid: &str, now: Instant) -> PopDecision {
        if let Some(ref err) = self.fatal_error {
            return PopDecision::Fatal(err.clone());
        }
        if self.providers.get(pid).is_some_and(|p| p.retired) {
            return PopDecision::Done;
        }
        let all_primary_done = self.completed_primary.len() >= self.total_chunks
            && self.main_queue.is_empty()
            && self.total_primary_in_flight == 0;

        let max_ewma = self.max_ewma_mbps();
        let healthy_fast = self.healthy_fast_count(now, max_ewma);
        let self_slow = self.is_slow(pid, max_ewma);
        let (self_paused, self_in_flight) = self
            .providers
            .get(pid)
            .map(|p| (p.is_paused(now), p.in_flight))
            .unwrap_or((false, 0));

        if all_primary_done {
            // Optional tail mirrors: only healthy non-slow providers pick them up; never block
            // completion waiting on a slow or cooled-down VPS for an optional mirror copy.
            if self_paused || (self_slow && healthy_fast > 0) {
                return PopDecision::Done;
            }
            if let Some(pos) = self.mirror_queue.iter().position(|(_, primary)| primary != pid) {
                let (route, _) = self.mirror_queue.remove(pos).unwrap();
                if let Some(p) = self.providers.get_mut(pid) {
                    p.in_flight += 1;
                }
                return PopDecision::Mirror(route);
            }
            return PopDecision::Done;
        }

        if self_paused {
            // If every provider is paused on backpressure/cooldown, wait briefly then retry.
            return PopDecision::Wait(Duration::from_millis(200));
        }

        if let Some(until) = self.global_backoff_until {
            if now < until {
                let wait = until.saturating_duration_since(now).min(Duration::from_millis(300));
                return PopDecision::Wait(wait.max(Duration::from_millis(50)));
            }
            self.global_backoff_until = None;
        }

        // Adaptive slow-provider throttle: if fast healthy providers exist, keep slow providers
        // at <= 1 in-flight chunk AND hold them off the final endgame chunks so no straggler
        // stalls completion!
        if self_slow && healthy_fast > 0 {
            if self_in_flight >= 1 || self.main_queue.len() <= healthy_fast.saturating_mul(2) {
                return PopDecision::Wait(Duration::from_millis(90));
            }
        }

        // Pick the first queued chunk whose retry backoff window has elapsed
        if let Some(pos) = self.main_queue.iter().position(|r| {
            self.chunk_ready_at
                .get(&r.chunk_index)
                .map_or(true, |&ready_at| now >= ready_at)
        }) {
            let route = self.main_queue.remove(pos).unwrap();
            self.chunk_ready_at.remove(&route.chunk_index);
            if self.completed_primary.contains(&route.chunk_index) {
                return PopDecision::Wait(Duration::from_millis(5));
            }
            self.total_primary_in_flight += 1;
            if let Some(p) = self.providers.get_mut(pid) {
                p.in_flight += 1;
            }
            return PopDecision::Primary(route);
        }

        if !self.main_queue.is_empty() {
            let earliest = self
                .main_queue
                .iter()
                .filter_map(|r| self.chunk_ready_at.get(&r.chunk_index).copied())
                .min();
            let wait = earliest
                .map(|t| t.saturating_duration_since(now))
                .unwrap_or(Duration::from_millis(100))
                .clamp(Duration::from_millis(50), Duration::from_millis(300));
            return PopDecision::Wait(wait);
        }

        // Main queue is empty, some primary chunks are still in flight: help mirror ready tails
        // if we are healthy & not slow, otherwise wait briefly in case an in-flight chunk fails.
        if !self_slow {
            if let Some(pos) = self.mirror_queue.iter().position(|(_, primary)| primary != pid) {
                let (route, _) = self.mirror_queue.remove(pos).unwrap();
                if let Some(p) = self.providers.get_mut(pid) {
                    p.in_flight += 1;
                }
                return PopDecision::Mirror(route);
            }
        }
        PopDecision::Wait(Duration::from_millis(40))
    }
}

async fn post_chunks_ready_with_retry(
    control: &ControlClient,
    transfer_id: &str,
    req: &RelayV2ChunksReadyRequest,
) -> anyhow::Result<Vec<u32>> {
    let mut delay = Duration::from_millis(100);
    for attempt in 1..=READY_REPORT_MAX_ATTEMPTS {
        match control.post_relay_v2_chunks_ready(transfer_id, req).await {
            Ok(acked) => return Ok(acked),
            Err(err) if attempt == READY_REPORT_MAX_ATTEMPTS => return Err(err),
            Err(err) => {
                tracing::warn!(%transfer_id, attempt, error = %err, "post_relay_v2_chunks_ready failed; retrying");
                tokio::time::sleep(delay).await;
                delay = (delay * 2).min(Duration::from_secs(2));
            }
        }
    }
    Ok(Vec::new())
}

async fn push_relay_v2_dynamic(
    init: &RelayV2InitResponse,
    file_path: PathBuf,
    client_for: ClientFor,
    chunk_concurrency: usize,
    shared_pool: Option<Arc<RelayV2SendPool>>,
    on_progress: Option<PushProgress>,
    control: Arc<ControlClient>,
) -> anyhow::Result<()> {
    if init.providers.is_empty() {
        anyhow::bail!("relay-v2 dynamic push has no providers");
    }

    let transfer_id = init.transfer_id.clone();
    let chunk_ttl_secs = init.relay_chunk_ttl_seconds;
    let total_chunks = init.chunk_routes.len();
    let provider_count = init.providers.len();

    let mut perf_map = HashMap::with_capacity(provider_count);
    for p in &init.providers {
        perf_map.insert(p.provider_id.clone(), ProviderPushPerf::default());
    }
    let state = Arc::new(Mutex::new(DynamicPushState {
        main_queue: init.chunk_routes.iter().cloned().collect(),
        mirror_queue: VecDeque::new(),
        completed_primary: HashSet::with_capacity(total_chunks),
        total_chunks,
        error_attempts: HashMap::new(),
        bp_requeues: HashMap::new(),
        chunk_ready_at: HashMap::new(),
        recent_provider_failures: Vec::new(),
        global_backoff_until: None,
        total_primary_in_flight: 0,
        fatal_error: None,
        providers: perf_map,
        pushed_by_provider: HashMap::new(),
        acked_by_receiver: HashSet::with_capacity(total_chunks),
    }));

    // Micro-batch ready-chunk announcer so the receiver starts pulling each chunk within ~80ms
    let (ready_tx, mut ready_rx) = mpsc::unbounded_channel::<RelayV2ReadyChunk>();
    let rep_control = Arc::clone(&control);
    let rep_tid = transfer_id.clone();
    let rep_state = Arc::clone(&state);
    let reporter_handle = tokio::spawn(async move {
        let mut batch: Vec<RelayV2ReadyChunk> = Vec::with_capacity(8);
        loop {
            let item = if batch.is_empty() {
                ready_rx.recv().await
            } else {
                match tokio::time::timeout(Duration::from_millis(80), ready_rx.recv()).await {
                    Ok(v) => v,
                    Err(_) => {
                        let flush = std::mem::take(&mut batch);
                        let acked = post_chunks_ready_with_retry(
                            &rep_control,
                            &rep_tid,
                            &RelayV2ChunksReadyRequest {
                                chunks: flush,
                                uploader_done: false,
                                provider_stats: HashMap::new(),
                            },
                        )
                        .await?;
                        if !acked.is_empty() {
                            rep_state.lock().unwrap().record_receiver_acks(&acked);
                        }
                        continue;
                    }
                }
            };
            match item {
                Some(rc) => {
                    batch.push(rc);
                    while batch.len() < 4 {
                        match ready_rx.try_recv() {
                            Ok(more) => batch.push(more),
                            Err(_) => break,
                        }
                    }
                    if batch.len() >= 4 {
                        let flush = std::mem::take(&mut batch);
                        let acked = post_chunks_ready_with_retry(
                            &rep_control,
                            &rep_tid,
                            &RelayV2ChunksReadyRequest {
                                chunks: flush,
                                uploader_done: false,
                                provider_stats: HashMap::new(),
                            },
                        )
                        .await?;
                        if !acked.is_empty() {
                            rep_state.lock().unwrap().record_receiver_acks(&acked);
                        }
                    }
                }
                None => {
                    if !batch.is_empty() {
                        let acked = post_chunks_ready_with_retry(
                            &rep_control,
                            &rep_tid,
                            &RelayV2ChunksReadyRequest {
                                chunks: batch,
                                uploader_done: false,
                                provider_stats: HashMap::new(),
                            },
                        )
                        .await?;
                        if !acked.is_empty() {
                            rep_state.lock().unwrap().record_receiver_acks(&acked);
                        }
                    }
                    return Ok::<(), anyhow::Error>(());
                }
            }
        }
    });

    let started = Instant::now();
    // Always enforce ONE bounded machine-wide lane pool (shared across all files when provided)
    // so multiple concurrent uploads never multiply streams and drown the uplink.
    let send_pool = match shared_pool {
        Some(pool) => pool,
        None => RelayV2SendPool::new(if chunk_concurrency == 0 {
            DEFAULT_SEND_GLOBAL_LANES
        } else {
            chunk_concurrency
        }),
    };
    let done_counter = Arc::new(AtomicU64::new(0));
    let mut worker_handles = Vec::new();

    for prov in &init.providers {
        let lanes = prov.parallelism_cap.clamp(1, 6);
        let rate_limit_mbps = prov.rate_limit_mbps.filter(|r| r.is_finite() && *r > 0.0);
        let rate_gate: Option<Arc<Mutex<Instant>>> =
            rate_limit_mbps.map(|_| Arc::new(Mutex::new(Instant::now())));
        for _ in 0..lanes {
            let pid = prov.provider_id.clone();
            let put_tmpl = prov.put_url_template.clone();
            let put_tok = prov.relay_put_token.clone();
            let state = Arc::clone(&state);
            let send_pool = Arc::clone(&send_pool);
            let file_path = file_path.clone();
            let client_for = Arc::clone(&client_for);
            let on_progress = on_progress.clone();
            let done_ctr = Arc::clone(&done_counter);
            let ready_tx = ready_tx.clone();
            let transfer_id_w = transfer_id.clone();
            let rate_gate = rate_gate.clone();

            worker_handles.push(tokio::spawn(async move {
                loop {
                    let permit = send_pool.acquire().await;
                    let work = {
                        let mut st = state.lock().unwrap();
                        st.decide_work(&pid, Instant::now())
                    };
                    let (route, is_primary) = match work {
                        PopDecision::Primary(r) => (r, true),
                        PopDecision::Mirror(r) => (r, false),
                        PopDecision::Wait(d) => {
                            drop(permit);
                            tokio::time::sleep(d).await;
                            continue;
                        }
                        PopDecision::Done => {
                            drop(permit);
                            break;
                        }
                        PopDecision::Fatal(err) => {
                            drop(permit);
                            return Err(anyhow::anyhow!(err));
                        }
                    };

                    let (offset, len, chunk_idx) = (route.offset, route.length, route.chunk_index);
                    let fpath = file_path.clone();
                    let read_res = tokio::task::spawn_blocking(move || -> anyhow::Result<Vec<u8>> {
                        let mut f = File::open(&fpath)?;
                        f.seek(SeekFrom::Start(offset))?;
                        let mut buf = vec![0u8; len as usize];
                        f.read_exact(&mut buf)?;
                        Ok(buf)
                    })
                    .await;

                    let bytes = match read_res {
                        Ok(Ok(b)) => b,
                        Ok(Err(e)) => {
                            let mut st = state.lock().unwrap();
                            if is_primary {
                                st.total_primary_in_flight = st.total_primary_in_flight.saturating_sub(1);
                                st.fatal_error.get_or_insert_with(|| format!("disk read failed: {e}"));
                            }
                            if let Some(p) = st.providers.get_mut(&pid) {
                                p.in_flight = p.in_flight.saturating_sub(1);
                            }
                            return Err(e);
                        }
                        Err(e) => {
                            let mut st = state.lock().unwrap();
                            if is_primary {
                                st.total_primary_in_flight = st.total_primary_in_flight.saturating_sub(1);
                                st.fatal_error.get_or_insert_with(|| format!("disk read panicked: {e}"));
                            }
                            if let Some(p) = st.providers.get_mut(&pid) {
                                p.in_flight = p.in_flight.saturating_sub(1);
                            }
                            return Err(anyhow::anyhow!("disk read panicked: {e}"));
                        }
                    };

                    if let (Some(mbps), Some(gate)) = (rate_limit_mbps, &rate_gate) {
                        let slot_dur = Duration::from_secs_f64((len as f64 * 8.0) / (mbps * 1_000_000.0));
                        let wait_until = {
                            let mut next = gate.lock().unwrap();
                            let now = Instant::now();
                            let start_at = if *next > now { *next } else { now };
                            *next = start_at + slot_dur;
                            start_at
                        };
                        let now = Instant::now();
                        if wait_until > now {
                            tokio::time::sleep(wait_until - now).await;
                        }
                    }

                    let digest = DualHasher::hash_bytes(&bytes);
                    let url = put_tmpl.replace("{chunk_index}", &chunk_idx.to_string());
                    let http = client_for(&url);
                    let put_started = Instant::now();
                    let outcome = send_put_with_stall_watchdog(
                        &http,
                        &url,
                        &put_tok,
                        &digest.sha256_prefixed,
                        &digest.blake3_hex,
                        chunk_ttl_secs,
                        Bytes::from(bytes),
                    )
                    .await;
                    let elapsed_ms = put_started.elapsed().as_millis().max(1) as u64;
                    let now = Instant::now();

                    let mut should_progress = false;
                    {
                        let mut st = state.lock().unwrap();
                        if let Some(p) = st.providers.get_mut(&pid) {
                            p.in_flight = p.in_flight.saturating_sub(1);
                        }
                        if is_primary {
                            st.total_primary_in_flight = st.total_primary_in_flight.saturating_sub(1);
                        }

                        match outcome {
                            PutOutcome::Ok => {
                                if let Some(p) = st.providers.get_mut(&pid) {
                                    p.record_ok(len, elapsed_ms);
                                }
                                let _ = ready_tx.send(RelayV2ReadyChunk {
                                    chunk_index: chunk_idx,
                                    provider_id: pid.clone(),
                                });
                                if is_primary {
                                    if st.completed_primary.insert(chunk_idx) {
                                        should_progress = true;
                                        st.pushed_by_provider
                                            .entry(pid.clone())
                                            .or_default()
                                            .push(route.clone());
                                        if route.tail_mirrored && provider_count >= 2 {
                                            st.mirror_queue.push_back((route, pid.clone()));
                                        }
                                    }
                                }
                            }
                            PutOutcome::Backpressure(msg) => {
                                if let Some(p) = st.providers.get_mut(&pid) {
                                    p.record_backpressure(now);
                                }
                                if is_primary {
                                    let count = st.bp_requeues.entry(chunk_idx).or_insert(0);
                                    *count += 1;
                                    let bp_cnt = *count;
                                    if bp_cnt <= DYNAMIC_CHUNK_MAX_BACKPRESSURE_REQUEUES {
                                        let wait_ms = (500u64 * u64::from(bp_cnt)).min(4_000);
                                        st.chunk_ready_at
                                            .insert(chunk_idx, now + Duration::from_millis(wait_ms));
                                        st.main_queue.push_back(route);
                                    } else {
                                        st.fatal_error.get_or_insert_with(|| {
                                            format!("relay-v2 chunk {chunk_idx} backpressure exhausted: {msg}")
                                        });
                                    }
                                }
                            }
                            PutOutcome::Error(msg) => {
                                if let Some(p) = st.providers.get_mut(&pid) {
                                    p.record_failure(now);
                                }
                                if st.maybe_retire(&pid) {
                                    tracing::warn!(transfer_id = %transfer_id_w, provider = %pid, error = %msg, "relay_v2 provider keeps failing; dropping it from this transfer");
                                }
                                // Multiple distinct providers failing together signals local uplink
                                // congestion: pause new dispatches briefly instead of burning attempts.
                                st.recent_provider_failures
                                    .retain(|(ts, _)| now.saturating_duration_since(*ts) <= Duration::from_secs(5));
                                st.recent_provider_failures.push((now, pid.clone()));
                                let distinct_failed: HashSet<&str> = st
                                    .recent_provider_failures
                                    .iter()
                                    .map(|(_, p)| p.as_str())
                                    .collect();
                                if distinct_failed.len() >= 2 {
                                    let pause_until = now + Duration::from_secs(4);
                                    if st.global_backoff_until.map_or(true, |cur| pause_until > cur) {
                                        st.global_backoff_until = Some(pause_until);
                                    }
                                }
                                if is_primary {
                                    let attempts = {
                                        let count = st.error_attempts.entry(chunk_idx).or_insert(0);
                                        *count += 1;
                                        *count
                                    };
                                    if attempts <= DYNAMIC_CHUNK_MAX_ERROR_ATTEMPTS {
                                        let backoff_secs = (1u64 << (attempts - 1).min(4)).min(30);
                                        st.chunk_ready_at
                                            .insert(chunk_idx, now + Duration::from_secs(backoff_secs));
                                        st.main_queue.push_back(route);
                                    } else {
                                        st.fatal_error.get_or_insert_with(|| {
                                            format!("relay-v2 chunk {chunk_idx} failed after {attempts} attempts ({pid}): {msg}")
                                        });
                                    }
                                }
                            }
                        }
                    }

                    if should_progress {
                        let total_done = done_ctr.fetch_add(len, Ordering::Relaxed) + len;
                        if let Some(ref cb) = on_progress {
                            let secs = started.elapsed().as_secs_f64().max(0.05);
                            let mbps = ((total_done as f64) * 8.0 / secs / 1_000_000.0 * 100.0).round() / 100.0;
                            cb(total_done, mbps);
                        }
                    }
                    drop(permit);
                }
                Ok::<(), anyhow::Error>(())
            }));
        }
    }

    // Drop our own sender clone so reporter_handle finishes once all worker handles finish
    drop(ready_tx);

    let mut first_err: Option<anyhow::Error> = None;
    for h in worker_handles {
        match h.await {
            Ok(Ok(())) => {}
            Ok(Err(e)) => {
                if first_err.is_none() {
                    first_err = Some(e);
                }
            }
            Err(e) => {
                if first_err.is_none() {
                    first_err = Some(anyhow::anyhow!("dynamic push worker panicked: {e}"));
                }
            }
        }
    }

    let rep_res = reporter_handle
        .await
        .map_err(|e| anyhow::anyhow!("chunks-ready reporter panicked: {e}"))?;

    let fatal_from_state = state.lock().unwrap().fatal_error.clone();
    if first_err.is_some() || fatal_from_state.is_some() {
        // Best-effort notify CP that uploader stopped so the NAS receiver immediately exits
        // and sends DELETE /agent/v2/relay/{tid} to free all relay RAM/spill instead of leaking!
        let _ = control
            .post_relay_v2_chunks_ready(
                &transfer_id,
                &RelayV2ChunksReadyRequest {
                    chunks: Vec::new(),
                    uploader_done: true,
                    provider_stats: HashMap::new(),
                },
            )
            .await;
        if let Some(err) = first_err {
            return Err(err);
        }
        anyhow::bail!("{}", fatal_from_state.unwrap());
    }
    rep_res?;

    // Finalize: announce uploader_done + measured provider stats to steer future sessions
    let stats_map: HashMap<String, RelayV2ProviderStat> = {
        let st = state.lock().unwrap();
        st.providers
            .iter()
            .filter(|(_, p)| p.chunks_ok > 0 || p.chunks_failed > 0)
            .map(|(pid, p)| (pid.clone(), p.to_stat()))
            .collect()
    };
    post_chunks_ready_with_retry(
        &control,
        &transfer_id,
        &RelayV2ChunksReadyRequest {
            chunks: Vec::new(),
            uploader_done: true,
            provider_stats: stats_map,
        },
    )
    .await?;

    Ok(())
}

/// Static-route pusher (used when `init.dynamic_routing == false` or against older control planes).
async fn push_relay_v2_static(
    init: &RelayV2InitResponse,
    file_path: PathBuf,
    client_for: ClientFor,
    chunk_concurrency: usize,
    shared_pool: Option<Arc<RelayV2SendPool>>,
    on_progress: Option<PushProgress>,
) -> anyhow::Result<()> {
    let chunk_ttl_secs = init.relay_chunk_ttl_seconds;
    let prov_map: HashMap<&str, (&str, &str)> = init
        .providers
        .iter()
        .map(|p| (p.provider_id.as_str(), (p.put_url_template.as_str(), p.relay_put_token.as_str())))
        .collect();

    let started = Instant::now();
    let send_pool = match shared_pool {
        Some(pool) => pool,
        None => RelayV2SendPool::new(if chunk_concurrency == 0 {
            DEFAULT_SEND_GLOBAL_LANES
        } else {
            chunk_concurrency
        }),
    };
    let done_counter = Arc::new(AtomicU64::new(0));
    let mut handles: Vec<tokio::task::JoinHandle<anyhow::Result<()>>> =
        Vec::with_capacity(init.chunk_routes.len());

    for route in &init.chunk_routes {
        let mut targets = Vec::new();
        for pid in &route.provider_ids {
            if let Some((tmpl, tok)) = prov_map.get(pid.as_str()) {
                let url = tmpl.replace("{chunk_index}", &route.chunk_index.to_string());
                targets.push((url, tok.to_string()));
            }
        }
        if targets.is_empty() {
            for h in &handles {
                h.abort();
            }
            anyhow::bail!("relay-v2 missing provider route for chunk {}", route.chunk_index);
        }

        let permit = send_pool.acquire().await;
        let file_path = file_path.clone();
        let client_for = Arc::clone(&client_for);
        let on_progress = on_progress.clone();
        let done_ctr = Arc::clone(&done_counter);
        let (offset, len) = (route.offset, route.length);

        handles.push(tokio::spawn(async move {
            let _permit = permit;
            let bytes = tokio::task::spawn_blocking(move || -> anyhow::Result<Vec<u8>> {
                let mut f = File::open(&file_path)?;
                f.seek(SeekFrom::Start(offset))?;
                let mut buf = vec![0u8; len as usize];
                f.read_exact(&mut buf)?;
                Ok(buf)
            })
            .await??;

            let digest = DualHasher::hash_bytes(&bytes);
            // Push to the primary (and, for tail chunks, the dual-mirrored secondary) in parallel.
            let mut push_tasks = Vec::with_capacity(targets.len());
            for (url, tok) in targets {
                let http = client_for(&url);
                let body = bytes.clone();
                let sha = digest.sha256_prefixed.clone();
                let b3 = digest.blake3_hex.clone();
                push_tasks.push(tokio::spawn(async move {
                    let mut last_err = None;
                    let mut plain_failures = 0u32;
                    for attempt in 0..RELAY_PUT_MAX_ATTEMPTS {
                        let mut put = http
                            .put(&url)
                            .bearer_auth(&tok)
                            .header("X-Chunk-SHA256", &sha)
                            .header("X-FogNAS-Blake3", &b3);
                        if let Some(ttl) = chunk_ttl_secs {
                            put = put.header("X-Relay-TTL-Seconds", ttl.to_string());
                        }
                        let backpressure = match put.body(body.clone()).send().await {
                            Ok(r) if r.status().is_success() => return Ok(()),
                            Ok(r) => {
                                let st = r.status();
                                last_err = Some(anyhow::anyhow!("relay-v2 chunk PUT failed: HTTP {st}"));
                                is_relay_backpressure(st)
                            }
                            Err(e) => {
                                last_err = Some(e.into());
                                false
                            }
                        };
                        if !backpressure {
                            // Real errors give up quickly; backpressure is worth waiting out.
                            plain_failures += 1;
                            if plain_failures >= 3 {
                                break;
                            }
                        }
                        let backoff_ms = if backpressure {
                            (500u64 << attempt.min(4)).min(8_000)
                        } else {
                            200 * u64::from(plain_failures)
                        };
                        tokio::time::sleep(Duration::from_millis(backoff_ms)).await;
                    }
                    Err(last_err.unwrap_or_else(|| anyhow::anyhow!("relay-v2 chunk PUT failed")))
                }));
            }

            let mut succeeded = 0usize;
            let mut first_err = None;
            for pt in push_tasks {
                match pt.await? {
                    Ok(()) => succeeded += 1,
                    Err(e) => {
                        first_err.get_or_insert(e);
                    }
                }
            }
            if succeeded == 0 {
                return Err(first_err.unwrap_or_else(|| anyhow::anyhow!("all relay-v2 puts failed")));
            }

            let total_done = done_ctr.fetch_add(len, Ordering::Relaxed) + len;
            if let Some(cb) = on_progress {
                let secs = started.elapsed().as_secs_f64().max(0.05);
                let mbps = ((total_done as f64) * 8.0 / secs / 1_000_000.0 * 100.0).round() / 100.0;
                cb(total_done, mbps);
            }
            Ok(())
        }));
    }

    let mut handles = handles.into_iter();
    while let Some(h) = handles.next() {
        let res = match h.await {
            Ok(r) => r,
            Err(join_err) => Err(anyhow::anyhow!("relay-v2 chunk task panicked: {join_err}")),
        };
        if let Err(err) = res {
            // Don't leave sibling PUTs streaming a file that has already failed.
            for rest in handles {
                rest.abort();
            }
            return Err(err);
        }
    }
    Ok(())
}

/// Why a transfer source cannot be served; sent to the control plane as the job's error.
fn resolve_fetch_source_checked(
    source_path: &str,
    expected_size_bytes: Option<u64>,
    allowed_roots: &[PathBuf],
    allowed_pull_prefixes: Option<&[String]>,
) -> Result<(PathBuf, u64), String> {
    let raw = std::path::Path::new(source_path);
    if !raw.is_absolute() {
        return Err("source_path_not_absolute".into());
    }
    // Resolve symlinks first, then require the real file to sit under a receive/library root,
    // so a bad transfer request cannot make this device send arbitrary files.
    let real = std::fs::canonicalize(raw).map_err(|_| "source_file_missing".to_string())?;
    let inside = allowed_roots
        .iter()
        .filter_map(|root| std::fs::canonicalize(root).ok())
        .any(|root| real.starts_with(&root));
    if !inside {
        return Err("source_outside_storage_roots".into());
    }
    // For cross-client pulls, also verify the canonicalized target stays inside the
    // source's configured pull allowlist prefixes (blocks intra-volume symlink escapes).
    if let Some(prefixes) = allowed_pull_prefixes {
        let allowed_by_pull = prefixes.iter().any(|prefix| {
            if prefix == "*" {
                return true;
            }
            std::fs::canonicalize(prefix)
                .map(|canon_prefix| real.starts_with(&canon_prefix))
                .unwrap_or(false)
        });
        if !allowed_by_pull {
            return Err("source_outside_pull_allowlist".into());
        }
    }
    let meta = std::fs::metadata(&real).map_err(|_| "source_file_missing".to_string())?;
    if !meta.is_file() {
        return Err("source_not_a_file".into());
    }
    let actual_size = meta.len();
    if actual_size == 0 {
        return Err("source_file_empty".into());
    }
    if let Some(expected) = expected_size_bytes {
        if expected > 0 && actual_size != expected {
            return Err(format!("source_size_changed: {} != {}", actual_size, expected));
        }
    }
    Ok((real, actual_size))
}

#[cfg(test)]
fn resolve_fetch_source(source_path: &str, size_bytes: u64, allowed_roots: &[PathBuf]) -> Result<PathBuf, String> {
    resolve_fetch_source_checked(source_path, Some(size_bytes), allowed_roots, None).map(|(p, _)| p)
}

fn hash_local_file_sync(path: &std::path::Path) -> anyhow::Result<(String, String)> {
    let mut f = File::open(path)?;
    let mut hasher = DualHasher::new();
    let mut buf = vec![0u8; 1024 * 1024];
    loop {
        let n = f.read(&mut buf)?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    let digest = hasher.finalize();
    Ok((digest.sha256_prefixed, digest.blake3_hex))
}

/// Serve one claimed D7 transfer (or legacy fetch): validate the local file, discover size/hash
/// if not pre-supplied, open the relay session toward the target client, and push all chunks.
pub async fn serve_relay_v2_fetch(
    control: &Arc<ControlClient>,
    job: &fognas_proto::schema::RelayV2FetchJob,
    allowed_roots: &[PathBuf],
    client_for: ClientFor,
    chunk_concurrency: usize,
) -> anyhow::Result<()> {
    serve_relay_v2_fetch_shared(control, job, allowed_roots, client_for, chunk_concurrency, None).await
}

/// Same as [`serve_relay_v2_fetch`], sharing one machine-wide [`RelayV2SendPool`] across all
/// concurrent transfer sends on the client device.
pub async fn serve_relay_v2_fetch_shared(
    control: &Arc<ControlClient>,
    job: &fognas_proto::schema::RelayV2FetchJob,
    allowed_roots: &[PathBuf],
    client_for: ClientFor,
    chunk_concurrency: usize,
    shared_pool: Option<Arc<RelayV2SendPool>>,
) -> anyhow::Result<()> {
    let expected_size = (job.size_bytes > 0).then_some(job.size_bytes);
    let (path, actual_size) = match resolve_fetch_source_checked(
        &job.source_path,
        expected_size,
        allowed_roots,
        job.allowed_pull_prefixes.as_deref(),
    ) {
        Ok(found) => found,
        Err(reason) => {
            control.fail_relay_v2_fetch(&job.fetch_id, &reason).await?;
            anyhow::bail!("transfer {} refused: {reason}", job.fetch_id);
        }
    };

    let (effective_hash, blake3_hash) = if job.content_hash.trim().is_empty() {
        // Keep the claimed transfer job alive while hashing multi-GB files on spinning NAS disks.
        let hb_cancel = tokio_util::sync::CancellationToken::new();
        let hb_cancel_bg = hb_cancel.clone();
        let hb_ctrl = Arc::clone(control);
        let hb_fetch_id = job.fetch_id.clone();
        let hb_task = tokio::spawn(async move {
            let mut tick = tokio::time::interval(Duration::from_secs(30));
            tick.tick().await; // skip immediate tick at t=0
            loop {
                tokio::select! {
                    _ = hb_cancel_bg.cancelled() => break,
                    _ = tick.tick() => {
                        if let Err(err) = hb_ctrl.heartbeat_relay_v2_transfer(&hb_fetch_id).await {
                            tracing::debug!(fetch_id = %hb_fetch_id, error = %err, "transfer hash-phase heartbeat failed");
                        }
                    }
                }
            }
        });

        let p = path.clone();
        let hash_res = tokio::task::spawn_blocking(move || hash_local_file_sync(&p)).await;
        hb_cancel.cancel();
        let _ = hb_task.await;

        match hash_res {
            Ok(Ok((sha, b3))) => (sha, Some(b3)),
            Ok(Err(err)) => {
                let reason = format!("source_hash_failed: {err}");
                let _ = control.fail_relay_v2_fetch(&job.fetch_id, &reason).await;
                anyhow::bail!("transfer {} refused: {reason}", job.fetch_id);
            }
            Err(err) => {
                let reason = format!("source_hash_task_panicked: {err}");
                let _ = control.fail_relay_v2_fetch(&job.fetch_id, &reason).await;
                anyhow::bail!("transfer {} refused: {reason}", job.fetch_id);
            }
        }
    } else {
        (job.content_hash.trim().to_string(), None)
    };

    let effective_name = if !job.file_name.trim().is_empty() {
        job.file_name.trim().to_string()
    } else {
        path.file_name()
            .and_then(|n| n.to_str())
            .filter(|s| !s.is_empty())
            .unwrap_or("transfer.bin")
            .to_string()
    };

    let chunk_size = fognas_proto::hash::adaptive_micro_chunk_size(actual_size);
    let max_providers = if actual_size >= 32 * 1024 * 1024 { 6 } else { 4 };
    let init = control
        .start_relay_v2_transfer(
            &job.fetch_id,
            chunk_size,
            blake3_hash.as_deref(),
            true,
            max_providers,
            Some(actual_size),
            Some(&effective_hash),
            Some(&effective_name),
        )
        .await?;
    if let Err(err) = push_relay_v2_file_shared(
        &init,
        path,
        client_for,
        chunk_concurrency,
        shared_pool,
        None,
        Some(Arc::clone(control)),
    )
    .await
    {
        let _ = control
            .fail_relay_v2_fetch(&job.fetch_id, &format!("source push failed: {err}"))
            .await;
        return Err(err);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn state_with(providers: &[&str], chunks: usize) -> DynamicPushState {
        DynamicPushState {
            main_queue: (0..chunks as u32)
                .map(|i| RelayV2ChunkRoute {
                    chunk_index: i,
                    offset: u64::from(i) * 4,
                    length: 4,
                    provider_ids: Vec::new(),
                    tail_mirrored: false,
                })
                .collect(),
            mirror_queue: VecDeque::new(),
            completed_primary: HashSet::new(),
            total_chunks: chunks,
            error_attempts: HashMap::new(),
            bp_requeues: HashMap::new(),
            chunk_ready_at: HashMap::new(),
            recent_provider_failures: Vec::new(),
            global_backoff_until: None,
            total_primary_in_flight: 0,
            fatal_error: None,
            providers: providers.iter().map(|p| (p.to_string(), ProviderPushPerf::default())).collect(),
            pushed_by_provider: HashMap::new(),
            acked_by_receiver: HashSet::new(),
        }
    }

    #[test]
    fn dead_provider_is_retired_only_while_another_is_healthy() {
        let now = Instant::now();
        let mut st = state_with(&["dead", "good"], 8);
        for _ in 0..PROVIDER_RETIRE_CONSECUTIVE_FAILURES {
            st.providers.get_mut("dead").unwrap().record_failure(now);
        }
        // Nobody has delivered yet: keep it, it may be the uplink, not the VPS.
        assert!(!st.maybe_retire("dead"));
        st.providers.get_mut("good").unwrap().record_ok(4, 10);
        // Simulate two chunks pushed to `dead`: one already downloaded/acked by receiver, one still in-flight
        let acked_chunk = st.main_queue.pop_front().unwrap();
        let lost_chunk = st.main_queue.pop_front().unwrap();
        st.completed_primary.insert(acked_chunk.chunk_index);
        st.completed_primary.insert(lost_chunk.chunk_index);
        st.pushed_by_provider
            .entry("dead".into())
            .or_default()
            .extend([acked_chunk.clone(), lost_chunk.clone()]);
        st.record_receiver_acks(&[acked_chunk.chunk_index]);

        assert!(st.maybe_retire("dead"));
        // Retiring `dead` must re-queue ONLY the unacked chunk, never the already-received chunk
        assert!(st.completed_primary.contains(&acked_chunk.chunk_index));
        assert!(!st.main_queue.iter().any(|r| r.chunk_index == acked_chunk.chunk_index));
        assert!(!st.completed_primary.contains(&lost_chunk.chunk_index));
        assert!(st.main_queue.iter().any(|r| r.chunk_index == lost_chunk.chunk_index));
        assert!(matches!(st.decide_work("dead", now + Duration::from_secs(60)), PopDecision::Done));
        assert!(matches!(st.decide_work("good", now), PopDecision::Primary(_)));

        // The last usable provider is never retired, however often it fails.
        let mut lone = state_with(&["only"], 2);
        for _ in 0..10 {
            lone.providers.get_mut("only").unwrap().record_failure(now);
        }
        assert!(!lone.maybe_retire("only"));

        // Two failing providers do not retire each other.
        let mut both = state_with(&["a", "b"], 2);
        for _ in 0..5 {
            both.providers.get_mut("a").unwrap().record_failure(now);
            both.providers.get_mut("b").unwrap().record_failure(now);
        }
        assert!(!both.maybe_retire("a") && !both.maybe_retire("b"));
    }

    #[test]
    fn fetch_source_must_be_an_unchanged_file_under_a_storage_root() {
        let root = tempfile::tempdir().unwrap();
        let outside = tempfile::tempdir().unwrap();
        let roots = vec![root.path().to_path_buf()];
        let good = root.path().join("a.bin");
        std::fs::write(&good, b"hello").unwrap();
        let stray = outside.path().join("secret");
        std::fs::write(&stray, b"hello").unwrap();

        assert_eq!(
            resolve_fetch_source(good.to_str().unwrap(), 5, &roots).unwrap(),
            std::fs::canonicalize(&good).unwrap()
        );
        assert_eq!(resolve_fetch_source("relative/a.bin", 5, &roots).unwrap_err(), "source_path_not_absolute");
        assert_eq!(
            resolve_fetch_source(root.path().join("gone").to_str().unwrap(), 5, &roots).unwrap_err(),
            "source_file_missing"
        );
        assert_eq!(
            resolve_fetch_source(stray.to_str().unwrap(), 5, &roots).unwrap_err(),
            "source_outside_storage_roots"
        );
        // `..` that escapes the root is caught after resolution, not by string prefix
        let escape = root.path().join("..").join(outside.path().file_name().unwrap()).join("secret");
        assert_eq!(
            resolve_fetch_source(escape.to_str().unwrap(), 5, &roots).unwrap_err(),
            "source_outside_storage_roots"
        );
        assert!(resolve_fetch_source(good.to_str().unwrap(), 6, &roots)
            .unwrap_err()
            .starts_with("source_size_changed"));
        assert_eq!(
            resolve_fetch_source(root.path().to_str().unwrap(), 0, &roots).unwrap_err(),
            "source_not_a_file"
        );
        // D7 transfers omit pre-computed size (size_bytes=0 / None): resolved size is discovered
        assert_eq!(
            resolve_fetch_source_checked(good.to_str().unwrap(), None, &roots, None).unwrap(),
            (std::fs::canonicalize(&good).unwrap(), 5)
        );
        let empty = root.path().join("empty.bin");
        std::fs::write(&empty, b"").unwrap();
        assert_eq!(
            resolve_fetch_source_checked(empty.to_str().unwrap(), None, &roots, None).unwrap_err(),
            "source_file_empty"
        );

        // Cross-client pull allowlist must also enforce canonicalized target (blocks intra-volume symlinks)
        let shared_dir = root.path().join("shared");
        let private_dir = root.path().join("private");
        std::fs::create_dir_all(&shared_dir).unwrap();
        std::fs::create_dir_all(&private_dir).unwrap();
        let shared_file = shared_dir.join("ok.bin");
        let private_file = private_dir.join("secret.bin");
        std::fs::write(&shared_file, b"public").unwrap();
        std::fs::write(&private_file, b"secret").unwrap();
        let pull_prefixes = vec![shared_dir.to_string_lossy().to_string()];

        assert_eq!(
            resolve_fetch_source_checked(
                shared_file.to_str().unwrap(),
                None,
                &roots,
                Some(&pull_prefixes),
            )
            .unwrap(),
            (std::fs::canonicalize(&shared_file).unwrap(), 6)
        );
        assert_eq!(
            resolve_fetch_source_checked(
                private_file.to_str().unwrap(),
                None,
                &roots,
                Some(&pull_prefixes),
            )
            .unwrap_err(),
            "source_outside_pull_allowlist"
        );
        #[cfg(unix)]
        {
            let evil_link = shared_dir.join("leak.bin");
            std::os::unix::fs::symlink(&private_file, &evil_link).unwrap();
            assert_eq!(
                resolve_fetch_source_checked(
                    evil_link.to_str().unwrap(),
                    None,
                    &roots,
                    Some(&pull_prefixes),
                )
                .unwrap_err(),
                "source_outside_pull_allowlist"
            );
        }
    }
}
