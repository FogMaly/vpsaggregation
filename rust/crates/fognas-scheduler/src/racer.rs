//! Multi-file Global Lane Pool with SRPT + Fast-Lane priority and
//! Two-Level Preemptive Tail Racing (mid-flight stall hedge + endgame split) with instant cancellation.

use std::collections::{HashMap, HashSet};
use std::future::Future;
use std::pin::Pin;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use bytes::Bytes;
use fognas_proto::hash::DualHasher;
use thiserror::Error;
use tokio::sync::mpsc;
use tokio_util::sync::CancellationToken;

use crate::bandit::{AdaptiveProviderPool, ProviderConfig, SchedulerConfig};

pub const FAST_LANE_MAX_BYTES: u64 = 16 * 1024 * 1024;

#[derive(Debug, Error)]
pub enum ChunkFetchError {
    #[error("cancelled by winning sibling")]
    Cancelled,
    #[error("timeout: {0}")]
    Timeout(String),
    #[error("network error: {0}")]
    Network(String),
    #[error("hash verification mismatch: {0}")]
    Integrity(String),
    #[error("fatal error: {0}")]
    Fatal(String),
}

impl ChunkFetchError {
    pub fn is_timeout(&self) -> bool {
        matches!(self, Self::Timeout(_))
    }
}

/// Shared atomic byte counter updated by streaming HTTP fetchers so the supervisor
/// can accurately compute live per-attempt throughput and ETA every 120ms.
#[derive(Debug, Default)]
pub struct ChunkProgressTracker {
    bytes_received: AtomicU64,
    first_byte_ms: AtomicU64,
}

impl ChunkProgressTracker {
    pub fn new() -> Arc<Self> {
        Arc::new(Self::default())
    }

    pub fn add_bytes(&self, n: u64, elapsed_ms: u64) {
        if self.bytes_received.fetch_add(n, Ordering::Relaxed) == 0 && n > 0 {
            self.first_byte_ms
                .store(elapsed_ms.max(1), Ordering::Relaxed);
        }
    }

    pub fn received(&self) -> u64 {
        self.bytes_received.load(Ordering::Relaxed)
    }

    pub fn ttfb_ms(&self) -> Option<u64> {
        let v = self.first_byte_ms.load(Ordering::Relaxed);
        if v > 0 { Some(v) } else { None }
    }
}

#[derive(Debug, Clone)]
pub struct ChunkFetchRequest {
    pub job_id: String,
    pub chunk_id: String,
    pub provider_id: String,
    pub offset: u64,
    pub length: u64,
    pub is_hedge: bool,
    pub is_split_tail: bool,
}

#[derive(Debug, Clone)]
pub struct ChunkFetchResult {
    pub bytes: Bytes,
    pub ttfb: Duration,
}

pub type BoxFetchFuture<'a> =
    Pin<Box<dyn Future<Output = Result<ChunkFetchResult, ChunkFetchError>> + Send + 'a>>;

/// Transport-agnostic fetcher trait implemented by `fognas-consumer` (HTTP/rustls) and unit tests.
pub trait ChunkFetcher: Send + Sync + 'static {
    fn fetch<'a>(
        &'a self,
        req: ChunkFetchRequest,
        cancel: CancellationToken,
        progress: Arc<ChunkProgressTracker>,
    ) -> BoxFetchFuture<'a>;
}

#[derive(Debug, Clone)]
pub struct WorkChunk {
    pub chunk_id: String,
    pub ordinal: usize,
    pub offset: u64,
    pub length: u64,
    pub primary_provider: String,
    pub allowed_providers: Vec<String>,
    pub expected_sha256: Option<String>,
    pub expected_blake3: Option<String>,
}

#[derive(Debug, Clone)]
pub struct CommitEvent {
    pub job_id: String,
    pub chunk_id: String,
    pub offset: u64,
    pub bytes: Bytes,
    pub provider_id: String,
    pub was_hedged: bool,
    pub was_split: bool,
    pub reassigned: bool,
}

pub type ChunkCommitFn =
    Arc<dyn Fn(CommitEvent) -> Result<(), String> + Send + Sync + 'static>;

pub struct EngineFileJob {
    pub job_id: String,
    pub total_bytes: u64,
    pub is_fast_lane: bool,
    pub providers: Vec<ProviderConfig>,
    pub chunks: Vec<WorkChunk>,
    pub on_commit: ChunkCommitFn,
}

#[derive(Debug, Clone)]
pub struct EngineJobOutcome {
    pub job_id: String,
    pub success: bool,
    pub error: Option<String>,
    pub bytes_transferred: u64,
    pub duration: Duration,
    pub providers_used: HashMap<String, String>,
    pub providers_failed: Vec<String>,
    pub provider_rates_mbps: HashMap<String, f64>,
    pub hedged_wins: u64,
    pub split_wins: u64,
    pub reassigned_chunks: u64,
    pub active_lanes_peak: usize,
}

struct InflightAttempt {
    attempt_id: u64,
    provider_id: String,
    started_at: Instant,
    cancel: CancellationToken,
    progress: Arc<ChunkProgressTracker>,
    length: u64,
}

struct SplitParts {
    /// First half `[chunk.offset .. split_offset)` bytes once received
    head_bytes: Option<(Bytes, String)>,
    /// Second half `[split_offset .. chunk.offset + chunk.length)` bytes once received
    tail_bytes: Option<(Bytes, String)>,
}

struct ChunkState {
    spec: WorkChunk,
    completed: bool,
    failures: u32,
    attempts: Vec<InflightAttempt>,
    split: Option<SplitParts>,
}

struct JobRuntime {
    job_id: String,
    total_bytes: u64,
    remaining_bytes: u64,
    is_fast_lane: bool,
    created_at: Instant,
    chunks: Vec<ChunkState>,
    on_commit: ChunkCommitFn,
    providers_used: HashMap<String, String>,
    providers_failed: HashSet<String>,
    hedged_wins: u64,
    split_wins: u64,
    reassigned_chunks: u64,
    fatal_error: Option<String>,
    finished: bool,
}

struct AttemptCompletion {
    job_idx: usize,
    chunk_idx: usize,
    attempt_id: u64,
    provider_id: String,
    length: u64,
    is_hedge: bool,
    is_split_tail: bool,
    elapsed: Duration,
    result: Result<ChunkFetchResult, ChunkFetchError>,
}

/// Executes 1..N concurrent file jobs inside a single Global Lane Pool with
/// SRPT + Fast-Lane priority, adaptive UCB1+AIMD provider selection, and preemptive tail racing.
pub struct GlobalTransferEngine {
    cfg: SchedulerConfig,
}

impl GlobalTransferEngine {
    pub fn new(cfg: SchedulerConfig) -> Self {
        Self { cfg }
    }

    pub async fn run_jobs<F: ChunkFetcher>(
        &self,
        jobs: Vec<EngineFileJob>,
        fetcher: Arc<F>,
    ) -> Vec<EngineJobOutcome> {
        if jobs.is_empty() {
            return Vec::new();
        }
        let mut pool = AdaptiveProviderPool::new(self.cfg.clone());
        let mut runtimes = Vec::with_capacity(jobs.len());
        let started_global = Instant::now();

        for job in jobs {
            pool.register_providers(&job.providers);
            let remaining: u64 = job.chunks.iter().map(|c| c.length).sum();
            let is_fast = job.is_fast_lane || job.total_bytes <= FAST_LANE_MAX_BYTES;
            let chunks = job
                .chunks
                .into_iter()
                .map(|spec| ChunkState {
                    spec,
                    completed: false,
                    failures: 0,
                    attempts: Vec::new(),
                    split: None,
                })
                .collect();
            runtimes.push(JobRuntime {
                job_id: job.job_id,
                total_bytes: job.total_bytes,
                remaining_bytes: remaining,
                is_fast_lane: is_fast,
                created_at: started_global,
                chunks,
                on_commit: job.on_commit,
                providers_used: HashMap::new(),
                providers_failed: HashSet::new(),
                hedged_wins: 0,
                split_wins: 0,
                reassigned_chunks: 0,
                fatal_error: None,
                finished: remaining == 0,
            });
        }

        let (tx, mut rx) = mpsc::unbounded_channel::<AttemptCompletion>();
        let mut next_attempt_id = 1u64;
        let mut tick = tokio::time::interval(self.cfg.supervisor_tick);
        tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);

        let completed_outcomes: Arc<Mutex<HashMap<usize, EngineJobOutcome>>> =
            Arc::new(Mutex::new(HashMap::new()));

        // Handle zero-chunk jobs immediately
        for (idx, rt) in runtimes.iter_mut().enumerate() {
            if rt.finished {
                completed_outcomes.lock().unwrap().insert(
                    idx,
                    build_outcome(rt, &pool, started_global.elapsed()),
                );
            }
        }

        loop {
            let now = Instant::now();
            self.dispatch_pending(
                &mut runtimes,
                &mut pool,
                &fetcher,
                &tx,
                &mut next_attempt_id,
                now,
            );
            self.dispatch_hedges_and_splits(
                &mut runtimes,
                &mut pool,
                &fetcher,
                &tx,
                &mut next_attempt_id,
                now,
            );

            if runtimes.iter().all(|rt| rt.finished) {
                break;
            }

            tokio::select! {
                Some(done) = rx.recv() => {
                    let now = Instant::now();
                    self.handle_completion(&mut runtimes, &mut pool, done, now, &completed_outcomes);
                }
                _ = tick.tick() => {
                    // Supervisor tick re-evaluates stall ETAs and launches hedges/splits on next loop iteration
                }
            }
        }

        let mut map = completed_outcomes.lock().unwrap();
        (0..runtimes.len())
            .map(|idx| {
                map.remove(&idx)
                    .unwrap_or_else(|| build_outcome(&runtimes[idx], &pool, started_global.elapsed()))
            })
            .collect()
    }

    fn dispatch_pending<F: ChunkFetcher>(
        &self,
        runtimes: &mut [JobRuntime],
        pool: &mut AdaptiveProviderPool,
        fetcher: &Arc<F>,
        tx: &mpsc::UnboundedSender<AttemptCompletion>,
        next_attempt_id: &mut u64,
        now: Instant,
    ) {
        let has_pending_fast = runtimes.iter().any(|rt| {
            !rt.finished
                && rt.is_fast_lane
                && rt
                    .chunks
                    .iter()
                    .any(|c| !c.completed && c.attempts.is_empty())
        });

        // Build SRPT + Fast-Lane priority order of active jobs
        let mut job_order: Vec<usize> = (0..runtimes.len())
            .filter(|&i| !runtimes[i].finished)
            .collect();
        job_order.sort_by(|&a, &b| {
            let ra = &runtimes[a];
            let rb = &runtimes[b];
            rb.is_fast_lane.cmp(&ra.is_fast_lane).then_with(|| {
                let age_a = now.duration_since(ra.created_at).as_secs_f64() + 1.0;
                let age_b = now.duration_since(rb.created_at).as_secs_f64() + 1.0;
                let score_a = ra.remaining_bytes as f64 / age_a.sqrt();
                let score_b = rb.remaining_bytes as f64 / age_b.sqrt();
                score_a.total_cmp(&score_b)
            })
        });

        let empty_excl = HashSet::new();
        for job_idx in job_order {
            loop {
                let is_fast = runtimes[job_idx].is_fast_lane;
                if !pool.can_allocate_lane(is_fast, has_pending_fast) {
                    break;
                }
                let Some(chunk_idx) = runtimes[job_idx]
                    .chunks
                    .iter()
                    .position(|c| !c.completed && c.attempts.is_empty())
                else {
                    break;
                };

                let allowed = runtimes[job_idx].chunks[chunk_idx]
                    .spec
                    .allowed_providers
                    .clone();
                let preferred = runtimes[job_idx].chunks[chunk_idx]
                    .spec
                    .primary_provider
                    .clone();

                let Some(provider_id) =
                    pool.acquire_provider(&allowed, Some(&preferred), &empty_excl, now)
                else {
                    break;
                };

                let chunk = &mut runtimes[job_idx].chunks[chunk_idx];
                spawn_attempt(
                    job_idx,
                    chunk_idx,
                    &runtimes[job_idx].job_id,
                    chunk,
                    provider_id,
                    chunk.spec.offset,
                    chunk.spec.length,
                    false,
                    false,
                    fetcher,
                    tx,
                    next_attempt_id,
                    now,
                );
            }
        }
    }

    fn dispatch_hedges_and_splits<F: ChunkFetcher>(
        &self,
        runtimes: &mut [JobRuntime],
        pool: &mut AdaptiveProviderPool,
        fetcher: &Arc<F>,
        tx: &mpsc::UnboundedSender<AttemptCompletion>,
        next_attempt_id: &mut u64,
        now: Instant,
    ) {
        for job_idx in 0..runtimes.len() {
            if runtimes[job_idx].finished {
                continue;
            }
            let has_unstarted = runtimes[job_idx]
                .chunks
                .iter()
                .any(|c| !c.completed && c.attempts.is_empty());
            let job_id = runtimes[job_idx].job_id.clone();

            for chunk_idx in 0..runtimes[job_idx].chunks.len() {
                if pool.total_active_lanes() >= pool.global_budget() {
                    return;
                }
                let chunk = &mut runtimes[job_idx].chunks[chunk_idx];
                if chunk.completed || chunk.attempts.is_empty() {
                    continue;
                }
                if chunk.attempts.len() >= self.cfg.max_hedges_per_chunk {
                    continue;
                }

                // Compute best current ETA among active full-chunk attempts
                let mut best_eta = f64::INFINITY;
                let mut oldest_elapsed = Duration::ZERO;
                let mut racing_providers = HashSet::new();
                for att in &chunk.attempts {
                    racing_providers.insert(att.provider_id.clone());
                    let elapsed = now.duration_since(att.started_at);
                    oldest_elapsed = oldest_elapsed.max(elapsed);
                    let recvd = att.progress.received();
                    let bytes_left = att.length.saturating_sub(recvd);
                    let rate = if elapsed.as_secs_f64() >= 0.25 && recvd > 0 {
                        (recvd as f64 / elapsed.as_secs_f64()).max(16_384.0)
                    } else {
                        16_384.0
                    };
                    let eta = bytes_left as f64 / rate;
                    best_eta = best_eta.min(eta);
                }

                if oldest_elapsed < self.cfg.hedge_min_elapsed {
                    continue;
                }

                // Level 1: Mid-flight Stall Hedging on a faster alternate provider
                if let Some(hedge_provider) = pool.acquire_hedge_provider(
                    &chunk.spec.allowed_providers,
                    &racing_providers,
                    best_eta,
                    chunk.spec.length,
                    now,
                ) {
                    // Level 2: If endgame (no unstarted chunks left) and chunk is large enough
                    // and first attempt already made > 20% progress, split the tail `[mid..end)`!
                    let first_recvd = chunk.attempts[0].progress.received();
                    let can_split = !has_unstarted
                        && chunk.split.is_none()
                        && chunk.attempts.len() == 1
                        && chunk.spec.length >= self.cfg.min_split_bytes
                        && first_recvd >= chunk.spec.length / 5
                        && first_recvd < (chunk.spec.length * 3) / 4;

                    if can_split {
                        let split_rel = (chunk.spec.length / 2).max(first_recvd + 64 * 1024);
                        if split_rel < chunk.spec.length {
                            let tail_offset = chunk.spec.offset + split_rel;
                            let tail_len = chunk.spec.length - split_rel;
                            chunk.split = Some(SplitParts {
                                head_bytes: None,
                                tail_bytes: None,
                            });
                            spawn_attempt(
                                job_idx,
                                chunk_idx,
                                &job_id,
                                chunk,
                                hedge_provider,
                                tail_offset,
                                tail_len,
                                false,
                                true,
                                fetcher,
                                tx,
                                next_attempt_id,
                                now,
                            );
                            continue;
                        }
                    }

                    // Otherwise launch full preemptive hedge race on faster provider
                    spawn_attempt(
                        job_idx,
                        chunk_idx,
                        &job_id,
                        chunk,
                        hedge_provider,
                        chunk.spec.offset,
                        chunk.spec.length,
                        true,
                        false,
                        fetcher,
                        tx,
                        next_attempt_id,
                        now,
                    );
                }
            }
        }
    }

    fn handle_completion(
        &self,
        runtimes: &mut [JobRuntime],
        pool: &mut AdaptiveProviderPool,
        done: AttemptCompletion,
        now: Instant,
        outcomes: &Arc<Mutex<HashMap<usize, EngineJobOutcome>>>,
    ) {
        let rt = &mut runtimes[done.job_idx];
        // Remove this attempt from inflight list
        rt.chunks[done.chunk_idx]
            .attempts
            .retain(|a| a.attempt_id != done.attempt_id);

        if rt.chunks[done.chunk_idx].completed {
            // Sibling already won & committed
            pool.record_cancelled(&done.provider_id);
            return;
        }

        match done.result {
            Ok(fetched) => {
                if fetched.bytes.len() as u64 != done.length {
                    pool.record_failure(&done.provider_id, false, now);
                    rt.providers_failed.insert(done.provider_id);
                    rt.chunks[done.chunk_idx].failures += 1;
                    check_chunk_exhausted(rt, done.chunk_idx, done.job_idx, pool, outcomes);
                    return;
                }

                // Handle split-tail completion vs full-chunk completion
                if done.is_split_tail {
                    pool.record_success(
                        &done.provider_id,
                        done.length,
                        done.elapsed,
                        fetched.ttfb,
                        now,
                    );
                    let ready_combined = if let Some(split) = rt.chunks[done.chunk_idx].split.as_mut()
                    {
                        split.tail_bytes = Some((fetched.bytes, done.provider_id.clone()));
                        if let Some((head, _)) = split.head_bytes.take() {
                            let (tail, tail_prov) = split.tail_bytes.take().unwrap();
                            let mut combined = Vec::with_capacity(head.len() + tail.len());
                            combined.extend_from_slice(&head);
                            combined.extend_from_slice(&tail);
                            Some((Bytes::from(combined), tail_prov))
                        } else {
                            None
                        }
                    } else {
                        None
                    };
                    if let Some((combined_bytes, tail_prov)) = ready_combined {
                        finalize_chunk_win(
                            rt,
                            done.chunk_idx,
                            combined_bytes,
                            tail_prov,
                            false,
                            true,
                            pool,
                            done.job_idx,
                            outcomes,
                        );
                    }
                    return;
                }

                // Full chunk arrived (verify hash before committing!)
                if let Err(msg) = verify_chunk_digest(&rt.chunks[done.chunk_idx].spec, &fetched.bytes)
                {
                    tracing::warn!(
                        chunk_id = %rt.chunks[done.chunk_idx].spec.chunk_id,
                        provider_id = %done.provider_id,
                        error = %msg,
                        "chunk digest mismatch; retrying on alternate provider"
                    );
                    pool.record_failure(&done.provider_id, false, now);
                    rt.providers_failed.insert(done.provider_id);
                    rt.chunks[done.chunk_idx].failures += 1;
                    check_chunk_exhausted(rt, done.chunk_idx, done.job_idx, pool, outcomes);
                    return;
                }

                pool.record_success(
                    &done.provider_id,
                    done.length,
                    done.elapsed,
                    fetched.ttfb,
                    now,
                );
                let elapsed_ms = done.elapsed.as_millis().max(1) as u64;
                let ttfb_ms = fetched.ttfb.as_millis() as u64;
                let mbps = ((done.length as f64) * 8.0 / (elapsed_ms as f64 / 1000.0) / 1_000_000.0
                    * 100.0)
                    .round()
                    / 100.0;
                tracing::info!(
                    job_id = %rt.job_id,
                    chunk_id = %rt.chunks[done.chunk_idx].spec.chunk_id,
                    provider_id = %done.provider_id,
                    bytes = done.length,
                    elapsed_ms,
                    ttfb_ms,
                    mbps,
                    hedged = done.is_hedge,
                    reassigned = done.provider_id != rt.chunks[done.chunk_idx].spec.primary_provider,
                    active_lanes = pool.total_active_lanes(),
                    global_budget = pool.global_budget(),
                    "chunk_completed"
                );
                finalize_chunk_win(
                    rt,
                    done.chunk_idx,
                    fetched.bytes,
                    done.provider_id,
                    done.is_hedge,
                    false,
                    pool,
                    done.job_idx,
                    outcomes,
                );
            }
            Err(ChunkFetchError::Cancelled) => {
                pool.record_cancelled(&done.provider_id);
            }
            Err(err) => {
                tracing::warn!(
                    job_id = %rt.job_id,
                    chunk_id = %rt.chunks[done.chunk_idx].spec.chunk_id,
                    provider_id = %done.provider_id,
                    elapsed_ms = done.elapsed.as_millis() as u64,
                    timeout = err.is_timeout(),
                    error = %err,
                    "chunk_attempt_failed"
                );
                pool.record_failure(&done.provider_id, err.is_timeout(), now);
                rt.providers_failed.insert(done.provider_id);
                rt.chunks[done.chunk_idx].failures += 1;
                if done.is_split_tail || rt.chunks[done.chunk_idx].attempts.is_empty() {
                    rt.chunks[done.chunk_idx].split = None;
                }
                check_chunk_exhausted(rt, done.chunk_idx, done.job_idx, pool, outcomes);
            }
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn spawn_attempt<F: ChunkFetcher>(
    job_idx: usize,
    chunk_idx: usize,
    job_id: &str,
    chunk: &mut ChunkState,
    provider_id: String,
    offset: u64,
    length: u64,
    is_hedge: bool,
    is_split_tail: bool,
    fetcher: &Arc<F>,
    tx: &mpsc::UnboundedSender<AttemptCompletion>,
    next_attempt_id: &mut u64,
    now: Instant,
) {
    let attempt_id = *next_attempt_id;
    *next_attempt_id += 1;
    let cancel = CancellationToken::new();
    let progress = ChunkProgressTracker::new();

    chunk.attempts.push(InflightAttempt {
        attempt_id,
        provider_id: provider_id.clone(),
        started_at: now,
        cancel: cancel.clone(),
        progress: Arc::clone(&progress),
        length,
    });

    let req = ChunkFetchRequest {
        job_id: job_id.to_string(),
        chunk_id: chunk.spec.chunk_id.clone(),
        provider_id: provider_id.clone(),
        offset,
        length,
        is_hedge,
        is_split_tail,
    };
    let fetcher_clone = Arc::clone(fetcher);
    let tx_clone = tx.clone();

    tokio::spawn(async move {
        let start = Instant::now();
        let res = fetcher_clone.fetch(req, cancel, progress).await;
        let _ = tx_clone.send(AttemptCompletion {
            job_idx,
            chunk_idx,
            attempt_id,
            provider_id,
            length,
            is_hedge,
            is_split_tail,
            elapsed: start.elapsed(),
            result: res,
        });
    });
}

#[allow(clippy::too_many_arguments)]
fn finalize_chunk_win(
    rt: &mut JobRuntime,
    chunk_idx: usize,
    bytes: Bytes,
    winner_provider: String,
    was_hedged: bool,
    was_split: bool,
    pool: &AdaptiveProviderPool,
    job_idx: usize,
    outcomes: &Arc<Mutex<HashMap<usize, EngineJobOutcome>>>,
) {
    let chunk = &mut rt.chunks[chunk_idx];
    if let Err(msg) = verify_chunk_digest(&chunk.spec, &bytes) {
        chunk.failures += 1;
        rt.fatal_error = Some(msg);
        return;
    }

    // Cancel every losing sibling attempt IMMEDIATELY!
    for loser in chunk.attempts.drain(..) {
        loser.cancel.cancel();
    }
    chunk.split = None;
    chunk.completed = true;

    let reassigned = winner_provider != chunk.spec.primary_provider;
    let event = CommitEvent {
        job_id: rt.job_id.clone(),
        chunk_id: chunk.spec.chunk_id.clone(),
        offset: chunk.spec.offset,
        bytes,
        provider_id: winner_provider.clone(),
        was_hedged,
        was_split,
        reassigned,
    };

    if let Err(commit_err) = (rt.on_commit)(event) {
        rt.fatal_error = Some(commit_err);
        rt.finished = true;
        cancel_all_job_attempts(rt);
        outcomes.lock().unwrap().insert(
            job_idx,
            build_outcome(rt, pool, rt.created_at.elapsed()),
        );
        return;
    }

    rt.remaining_bytes = rt.remaining_bytes.saturating_sub(chunk.spec.length);
    rt.providers_used
        .insert(chunk.spec.chunk_id.clone(), winner_provider);
    if was_hedged {
        rt.hedged_wins += 1;
    }
    if was_split {
        rt.split_wins += 1;
    }
    if reassigned {
        rt.reassigned_chunks += 1;
    }

    if rt.chunks.iter().all(|c| c.completed) {
        rt.finished = true;
        outcomes.lock().unwrap().insert(
            job_idx,
            build_outcome(rt, pool, rt.created_at.elapsed()),
        );
    }
}

fn check_chunk_exhausted(
    rt: &mut JobRuntime,
    chunk_idx: usize,
    job_idx: usize,
    pool: &AdaptiveProviderPool,
    outcomes: &Arc<Mutex<HashMap<usize, EngineJobOutcome>>>,
) {
    let chunk = &rt.chunks[chunk_idx];
    let max_failures = (chunk.spec.allowed_providers.len() as u32).max(1) * 4;
    if chunk.failures >= max_failures && chunk.attempts.is_empty() {
        rt.fatal_error = Some(format!(
            "chunk {} exhausted {} retries across all providers",
            chunk.spec.chunk_id, chunk.failures
        ));
        rt.finished = true;
        cancel_all_job_attempts(rt);
        outcomes.lock().unwrap().insert(
            job_idx,
            build_outcome(rt, pool, rt.created_at.elapsed()),
        );
    }
}

fn cancel_all_job_attempts(rt: &mut JobRuntime) {
    for c in &mut rt.chunks {
        for att in c.attempts.drain(..) {
            att.cancel.cancel();
        }
    }
}

fn verify_chunk_digest(spec: &WorkChunk, bytes: &[u8]) -> Result<(), String> {
    if spec.expected_sha256.is_none() && spec.expected_blake3.is_none() {
        return Ok(());
    }
    let digest = DualHasher::hash_bytes(bytes);
    if let Some(exp_b3) = &spec.expected_blake3 {
        if !digest.blake3_hex.eq_ignore_ascii_case(exp_b3.trim()) {
            return Err(format!(
                "chunk {} blake3 mismatch: expected {} got {}",
                spec.chunk_id, exp_b3, digest.blake3_hex
            ));
        }
    }
    if let Some(exp_sha) = &spec.expected_sha256 {
        let exp_clean = exp_sha
            .trim()
            .strip_prefix("sha256:")
            .unwrap_or(exp_sha.trim());
        if !digest.sha256_hex.eq_ignore_ascii_case(exp_clean) {
            return Err(format!(
                "chunk {} sha256 mismatch: expected {} got {}",
                spec.chunk_id, exp_clean, digest.sha256_hex
            ));
        }
    }
    Ok(())
}

fn build_outcome(
    rt: &JobRuntime,
    pool: &AdaptiveProviderPool,
    duration: Duration,
) -> EngineJobOutcome {
    let mut failed: Vec<String> = rt.providers_failed.iter().cloned().collect();
    failed.sort();
    EngineJobOutcome {
        job_id: rt.job_id.clone(),
        success: rt.fatal_error.is_none() && rt.chunks.iter().all(|c| c.completed),
        error: rt.fatal_error.clone(),
        bytes_transferred: rt.total_bytes.saturating_sub(rt.remaining_bytes),
        duration,
        providers_used: rt.providers_used.clone(),
        providers_failed: failed,
        provider_rates_mbps: pool.rates_mbps(),
        hedged_wins: rt.hedged_wins,
        split_wins: rt.split_wins,
        reassigned_chunks: rt.reassigned_chunks,
        active_lanes_peak: pool.active_lanes_peak(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicUsize;

    struct SimFetcher {
        payloads: HashMap<String, Bytes>,
        delays_ms: HashMap<String, u64>,
        cancelled_count: Arc<AtomicUsize>,
    }

    impl ChunkFetcher for SimFetcher {
        fn fetch<'a>(
            &'a self,
            req: ChunkFetchRequest,
            cancel: CancellationToken,
            progress: Arc<ChunkProgressTracker>,
        ) -> BoxFetchFuture<'a> {
            let data = self.payloads[&req.job_id]
                .slice(req.offset as usize..(req.offset + req.length) as usize);
            let delay_ms = *self.delays_ms.get(&req.provider_id).unwrap_or(&10);
            let cancelled_count = Arc::clone(&self.cancelled_count);

            Box::pin(async move {
                tokio::select! {
                    _ = cancel.cancelled() => {
                        cancelled_count.fetch_add(1, Ordering::Relaxed);
                        Err(ChunkFetchError::Cancelled)
                    }
                    _ = tokio::time::sleep(Duration::from_millis(delay_ms)) => {
                        progress.add_bytes(data.len() as u64, delay_ms);
                        Ok(ChunkFetchResult {
                            bytes: data,
                            ttfb: Duration::from_millis(delay_ms.min(50)),
                        })
                    }
                }
            })
        }
    }

    #[tokio::test]
    async fn preemptive_tail_hedge_cancels_stalled_provider_and_avoids_tail_stall() {
        let chunk_len = 64 * 1024usize;
        let full: Vec<u8> = (0..(chunk_len * 4)).map(|i| (i % 251) as u8).collect();
        let mut payloads = HashMap::new();
        payloads.insert("job_tail".into(), Bytes::from(full.clone()));

        let mut delays_ms = HashMap::new();
        delays_ms.insert("prov-fast".into(), 10);
        delays_ms.insert("prov-stall".into(), 4_000); // 4-second stall!

        let cancelled = Arc::new(AtomicUsize::new(0));
        let fetcher = Arc::new(SimFetcher {
            payloads,
            delays_ms,
            cancelled_count: Arc::clone(&cancelled),
        });

        let assembled = Arc::new(Mutex::new(vec![0u8; full.len()]));
        let assembled_cb = Arc::clone(&assembled);

        let chunks: Vec<WorkChunk> = (0..4)
            .map(|i| {
                let off = (i * chunk_len) as u64;
                let slice = &full[off as usize..off as usize + chunk_len];
                let d = DualHasher::hash_bytes(slice);
                WorkChunk {
                    chunk_id: format!("c{i}"),
                    ordinal: i,
                    offset: off,
                    length: chunk_len as u64,
                    // Intentionally assign half the chunks to the stalled provider
                    primary_provider: if i % 2 == 0 {
                        "prov-stall".into()
                    } else {
                        "prov-fast".into()
                    },
                    allowed_providers: vec!["prov-stall".into(), "prov-fast".into()],
                    expected_sha256: Some(d.sha256_hex),
                    expected_blake3: Some(d.blake3_hex),
                }
            })
            .collect();

        let cfg = SchedulerConfig {
            hedge_min_elapsed: Duration::from_millis(80),
            hedge_min_eta_secs: 0.2,
            hedge_eta_ratio: 1.5,
            supervisor_tick: Duration::from_millis(30),
            ..SchedulerConfig::default()
        };

        let engine = GlobalTransferEngine::new(cfg);
        let started = Instant::now();
        let outcomes = engine
            .run_jobs(
                vec![EngineFileJob {
                    job_id: "job_tail".into(),
                    total_bytes: full.len() as u64,
                    is_fast_lane: false,
                    providers: vec![
                        ProviderConfig {
                            provider_id: "prov-stall".into(),
                            parallelism_cap: 2,
                        },
                        ProviderConfig {
                            provider_id: "prov-fast".into(),
                            parallelism_cap: 4,
                        },
                    ],
                    chunks,
                    on_commit: Arc::new(move |evt| {
                        let mut buf = assembled_cb.lock().unwrap();
                        buf[evt.offset as usize..evt.offset as usize + evt.bytes.len()]
                            .copy_from_slice(&evt.bytes);
                        Ok(())
                    }),
                }],
                fetcher,
            )
            .await;

        let elapsed = started.elapsed();
        // Give cancelled spawned tasks one runtime tick to observe CancellationToken
        tokio::task::yield_now().await;
        tokio::time::sleep(Duration::from_millis(5)).await;
        let out = &outcomes[0];
        assert!(out.success);
        assert_eq!(*assembled.lock().unwrap(), full);
        assert!(
            elapsed < Duration::from_millis(900),
            "hedging should beat 4000ms stall cleanly, took {:?}",
            elapsed
        );
        assert!(out.hedged_wins >= 1 || out.reassigned_chunks >= 1);
        assert!(
            cancelled.load(Ordering::Relaxed) >= 1,
            "losing stalled attempt must be cancelled immediately"
        );
    }

    #[tokio::test]
    async fn multi_file_fast_lane_finishes_small_file_ahead_of_large_bulk_file() {
        let large_chunk = 64 * 1024usize;
        let large_bytes = vec![0xAAu8; large_chunk * 10];
        let small_bytes = vec![0xBBu8; 32 * 1024];

        let mut payloads = HashMap::new();
        payloads.insert("bulk_movie".into(), Bytes::from(large_bytes.clone()));
        payloads.insert("small_doc".into(), Bytes::from(small_bytes.clone()));

        let mut delays_ms = HashMap::new();
        delays_ms.insert("p1".into(), 35);

        let fetcher = Arc::new(SimFetcher {
            payloads,
            delays_ms,
            cancelled_count: Arc::new(AtomicUsize::new(0)),
        });

        let finish_order = Arc::new(Mutex::new(Vec::<String>::new()));
        let fo_bulk = Arc::clone(&finish_order);
        let bulk_done = Arc::new(AtomicUsize::new(0));
        let fo_small = Arc::clone(&finish_order);

        let bulk_chunks: Vec<WorkChunk> = (0..10)
            .map(|i| WorkChunk {
                chunk_id: format!("b{i}"),
                ordinal: i,
                offset: (i * large_chunk) as u64,
                length: large_chunk as u64,
                primary_provider: "p1".into(),
                allowed_providers: vec!["p1".into()],
                expected_sha256: None,
                expected_blake3: None,
            })
            .collect();

        let small_chunks = vec![WorkChunk {
            chunk_id: "s0".into(),
            ordinal: 0,
            offset: 0,
            length: small_bytes.len() as u64,
            primary_provider: "p1".into(),
            allowed_providers: vec!["p1".into()],
            expected_sha256: None,
            expected_blake3: None,
        }];

        let engine = GlobalTransferEngine::new(SchedulerConfig {
            min_global_lanes: 2,
            initial_global_lanes: 3,
            max_global_lanes: 3,
            fast_lane_reserved: 1,
            ..SchedulerConfig::default()
        });

        let outcomes = engine
            .run_jobs(
                vec![
                    EngineFileJob {
                        job_id: "bulk_movie".into(),
                        total_bytes: 100 * 1024 * 1024, // Marked > 16 MiB bulk
                        is_fast_lane: false,
                        providers: vec![ProviderConfig {
                            provider_id: "p1".into(),
                            parallelism_cap: 3,
                        }],
                        chunks: bulk_chunks,
                        on_commit: Arc::new(move |_| {
                            if bulk_done.fetch_add(1, Ordering::Relaxed) + 1 == 10 {
                                fo_bulk.lock().unwrap().push("bulk_movie".into());
                            }
                            Ok(())
                        }),
                    },
                    EngineFileJob {
                        job_id: "small_doc".into(),
                        total_bytes: small_bytes.len() as u64,
                        is_fast_lane: true,
                        providers: vec![ProviderConfig {
                            provider_id: "p1".into(),
                            parallelism_cap: 3,
                        }],
                        chunks: small_chunks,
                        on_commit: Arc::new(move |_| {
                            fo_small.lock().unwrap().push("small_doc".into());
                            Ok(())
                        }),
                    },
                ],
                fetcher,
            )
            .await;

        assert!(outcomes.iter().all(|o| o.success));
        assert_eq!(
            *finish_order.lock().unwrap(),
            vec!["small_doc".to_string(), "bulk_movie".to_string()],
            "Fast-Lane small file must complete ahead of large bulk transfer"
        );
    }
}
