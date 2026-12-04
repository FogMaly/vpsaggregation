//! CLI daemon entrypoint for `fognas-consumer` (Synology NAS / Linux / Windows receiver).

use std::collections::HashSet;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use clap::Parser;
use fognas_proto::schema::DataPlaneStatusPayload;
use fognas_scheduler::SchedulerConfig;
use fognas_storage::volume::{
    parse_octal_mode, parse_volume_roots, resolve_owner_ids, PlacementMode,
    DEFAULT_VOLUME_RESERVE_BYTES,
};

use fognas_consumer::control::ControlClient;
use fognas_consumer::fetcher::HttpRangeChunkFetcher;
use fognas_consumer::landing_audit::run_landing_audit;
use fognas_consumer::relay_v2::{execute_relay_v2_batch_shared, RelayV2ChunkFetcher, RelayV2RecvPool};
use fognas_consumer::relay_v2_send::{serve_relay_v2_fetch_shared, RelayV2SendPool};
use fognas_consumer::runner::{execute_plans_batch, ConsumerRuntimeConfig};
use fognas_proto::hash::DualHasher;

#[derive(Debug, Parser)]
#[command(name = "fognas-consumer", about = "FogNAS single-binary Rust Consumer daemon for Synology NAS")]
struct Args {
    #[arg(long, env = "VPSAGG_CONTROL_URL")]
    control_url: String,

    #[arg(long, env = "VPSAGG_NODE_ID")]
    node_id: String,

    #[arg(long, env = "VPSAGG_NODE_TOKEN")]
    node_token: String,

    /// Stable worker ID (honors existing NAS `VPSAGG_WORKER_ID` when set).
    #[arg(long, env = "VPSAGG_WORKER_ID")]
    worker_id: Option<String>,

    /// Primary download directory (compatible with `VPSAGG_OUTPUT_DIR`,
    /// `VPSAGG_DOWNLOAD_ROOT`, and `VPSAGG_DOWNLOAD_DIR`).
    #[arg(long, env = "VPSAGG_OUTPUT_DIR")]
    output_dir: Option<PathBuf>,

    #[arg(long, env = "VPSAGG_VOLUME_ROOTS")]
    volume_roots: Option<String>,

    #[arg(long, env = "VPSAGG_DEFAULT_VOLUME")]
    default_volume: Option<String>,

    #[arg(long, env = "VPSAGG_DEFAULT_ACCOUNT", default_value = "FogMaly")]
    default_account: String,

    #[arg(long, env = "VPSAGG_PLACEMENT_MODE", default_value = "move")]
    placement_mode: String,

    #[arg(long, env = "VPSAGG_FILE_MODE", default_value = "0664")]
    file_mode: String,

    #[arg(long, env = "VPSAGG_DIR_MODE", default_value = "0775")]
    dir_mode: String,

    #[arg(long, env = "VPSAGG_STORAGE_OWNER")]
    storage_owner: Option<String>,

    #[arg(long, env = "VPSAGG_VOLUME_RESERVE_BYTES", default_value_t = DEFAULT_VOLUME_RESERVE_BYTES)]
    reserve_bytes: u64,

    /// Control-plane CA bundle (falls back to `SSL_CERT_FILE` used by Synology systemd units).
    #[arg(long, env = "VPSAGG_CONTROL_CA_FILE")]
    control_ca_file: Option<PathBuf>,

    /// Provider private CA bundle (compatible with existing NAS `VPSAGG_DATA_CA_FILE`).
    #[arg(long, env = "VPSAGG_PROVIDER_CA_FILE")]
    provider_ca_file: Option<PathBuf>,

    /// Reverse relay origin (e.g. `https://v.fogidc.com`) matching `VPSAGG_REVERSE_RELAY_ORIGIN`.
    #[arg(long, env = "VPSAGG_REVERSE_RELAY_ORIGIN")]
    reverse_relay_origin: Option<String>,

    /// Optional state directory for `consumer-control-status.json` & `data-plane-control-status.json`.
    #[arg(long, env = "VPSAGG_DATA_PLANE_STATE_ROOT")]
    state_root: Option<PathBuf>,

    /// Optional canonical 64-hex release digest (defaults to current binary SHA-256).
    #[arg(long, env = "VPSAGG_RELEASE_SHA256")]
    release_sha256: Option<String>,

    /// Max concurrent sessions/plans claimed per poll (`0` = unlimited, claims up to 1000/poll).
    #[arg(long, env = "VPSAGG_MAX_CONCURRENT_PLANS", default_value_t = 0)]
    max_concurrent_plans: usize,

    /// Machine-wide shared chunk download lane cap across ALL concurrent sessions (default 16).
    #[arg(long, env = "VPSAGG_MAX_GLOBAL_LANES", default_value_t = 16)]
    max_global_lanes: usize,

    /// Concurrent relay-v2 receiving slots (`0` = unlimited sessions sharing one global lane pool).
    #[arg(long, env = "VPSAGG_RELAY_V2_CONCURRENT_BATCHES", default_value_t = 0)]
    relay_v2_concurrent_batches: usize,

    /// Hours between checks that recorded landings still exist on this storage device (0 = off).
    #[arg(long, env = "VPSAGG_LANDING_AUDIT_HOURS", default_value_t = 6)]
    landing_audit_hours: u64,

    /// Concurrent relay-v2 fetch sends (`0` = unlimited fetches sharing one global send pool).
    #[arg(long, env = "VPSAGG_RELAY_V2_CONCURRENT_FETCHES", default_value_t = 0)]
    relay_v2_concurrent_fetches: usize,

    /// Machine-wide shared chunk push lane cap across ALL concurrent fetch sends (default 12).
    #[arg(long, env = "VPSAGG_FETCH_CHUNK_CONCURRENCY", default_value_t = 12)]
    fetch_chunk_concurrency: usize,

    #[arg(long, alias = "interval", env = "VPSAGG_POLL_INTERVAL_SECS", default_value_t = 1)]
    poll_interval_secs: u64,

    #[arg(long)]
    once: bool,

    /// Work this process takes on: `v1` (download plans + data-plane heartbeat) and/or
    /// `relay_v2`. `relay_v2` alone lets it run beside the Python NAS consumer: it then
    /// sends no data-plane heartbeat (which would supersede the Python process's status
    /// generation) and never claims v1 plans or writes the shared status files.
    #[arg(long, env = "VPSAGG_CONSUMER_MODES", default_value = "v1,relay_v2")]
    modes: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct ConsumerModes {
    v1: bool,
    relay_v2: bool,
}

fn parse_consumer_modes(raw: &str) -> anyhow::Result<ConsumerModes> {
    let mut modes = ConsumerModes { v1: false, relay_v2: false };
    for token in raw.split(',').map(str::trim).filter(|t| !t.is_empty()) {
        match token {
            "v1" => modes.v1 = true,
            "relay_v2" => modes.relay_v2 = true,
            other => anyhow::bail!("unknown VPSAGG_CONSUMER_MODES entry: {other}"),
        }
    }
    if !modes.v1 && !modes.relay_v2 {
        anyhow::bail!("VPSAGG_CONSUMER_MODES must enable v1 and/or relay_v2");
    }
    Ok(modes)
}

fn non_empty_env_path(keys: &[&str]) -> Option<PathBuf> {
    for key in keys {
        if let Ok(val) = std::env::var(key) {
            let trimmed = val.trim();
            if !trimmed.is_empty() {
                return Some(PathBuf::from(trimmed));
            }
        }
    }
    None
}

fn resolve_output_dir(explicit: Option<PathBuf>) -> PathBuf {
    explicit
        .filter(|p| !p.as_os_str().is_empty())
        .or_else(|| non_empty_env_path(&["VPSAGG_DOWNLOAD_ROOT", "VPSAGG_DOWNLOAD_DIR"]))
        .unwrap_or_else(|| PathBuf::from("./downloads"))
}

fn resolve_provider_ca_file(explicit: Option<PathBuf>) -> Option<PathBuf> {
    explicit
        .filter(|p| !p.as_os_str().is_empty())
        .or_else(|| non_empty_env_path(&["VPSAGG_DATA_CA_FILE"]))
}

fn resolve_control_ca_file(explicit: Option<PathBuf>) -> Option<PathBuf> {
    explicit
        .filter(|p| !p.as_os_str().is_empty())
        .or_else(|| non_empty_env_path(&["SSL_CERT_FILE"]))
}

fn resolve_worker_id(explicit: Option<&str>, node_id: &str) -> String {
    explicit
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(ToOwned::to_owned)
        .unwrap_or_else(|| format!("{node_id}:rust:{}", std::process::id()))
}

fn resolve_release_sha256(explicit: Option<&str>) -> String {
    if let Some(raw) = explicit.map(str::trim) {
        if raw.len() == 64 && raw.bytes().all(|b| b.is_ascii_hexdigit()) {
            return raw.to_ascii_lowercase();
        }
    }
    current_binary_sha256()
}

fn write_state_json(state_root: Option<&PathBuf>, filename: &str, payload: &serde_json::Value) {
    let Some(dir) = state_root else {
        return;
    };
    if std::fs::create_dir_all(dir).is_err() {
        return;
    }
    let target = dir.join(filename);
    let tmp = dir.join(format!(".{filename}.tmp.{}", std::process::id()));
    if let Ok(bytes) = serde_json::to_vec(payload) {
        if std::fs::write(&tmp, bytes).is_ok() {
            let _ = std::fs::rename(&tmp, &target);
        }
    }
}

fn unix_now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

/// Compute the real 64-char hex SHA-256 of the running binary for strict control-plane heartbeat validation.
fn current_binary_sha256() -> String {
    use std::io::Read;
    let Ok(exe) = std::env::current_exe() else {
        return "0".repeat(64);
    };
    let Ok(mut f) = std::fs::File::open(exe) else {
        return "0".repeat(64);
    };
    let mut h = DualHasher::new();
    let mut buf = vec![0u8; 256 * 1024];
    loop {
        match f.read(&mut buf) {
            Ok(0) => break,
            Ok(n) => h.update(&buf[..n]),
            Err(_) => return "0".repeat(64),
        }
    }
    h.finalize().sha256_hex
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "fognas_consumer=info,fognas_scheduler=info".into()),
        )
        .init();

    let _ = rustls::crypto::ring::default_provider().install_default();
    let args = Args::parse();
    let modes = parse_consumer_modes(&args.modes)?;

    let output_dir = resolve_output_dir(args.output_dir);
    let control_ca_file = resolve_control_ca_file(args.control_ca_file);
    let provider_ca_file = resolve_provider_ca_file(args.provider_ca_file);
    let worker_id = resolve_worker_id(args.worker_id.as_deref(), &args.node_id);
    let release_sha256 = resolve_release_sha256(args.release_sha256.as_deref());
    let state_root = args.state_root.clone();

    let control = Arc::new(ControlClient::new(
        &args.control_url,
        &args.node_token,
        control_ca_file.as_deref(),
        Duration::from_secs(20),
    )?);
    let fetcher = Arc::new(HttpRangeChunkFetcher::new(
        provider_ca_file.as_deref(),
        Duration::from_secs(15),
        Duration::from_secs(25),
    )?);
    let relay_v2_fetcher = Arc::new(
        RelayV2ChunkFetcher::new(provider_ca_file.as_deref(), 15_000, Duration::from_secs(120))?
            .with_reverse_relay_origin(args.reverse_relay_origin.as_deref())?,
    );

    let runtime_cfg = ConsumerRuntimeConfig {
        worker_id: worker_id.clone(),
        output_dir: output_dir.clone(),
        volume_roots: parse_volume_roots(args.volume_roots.as_deref()),
        default_volume: args.default_volume.clone(),
        default_account: args.default_account.clone(),
        placement_mode: PlacementMode::parse(Some(&args.placement_mode)),
        file_mode: Some(parse_octal_mode(Some(&args.file_mode), 0o664)),
        dir_mode: Some(parse_octal_mode(Some(&args.dir_mode), 0o775)),
        owner_ids: resolve_owner_ids(args.storage_owner.as_deref()),
        reserve_bytes: args.reserve_bytes,
        lease_seconds: 60,
        scheduler_cfg: SchedulerConfig {
            max_global_lanes: args.max_global_lanes,
            ..SchedulerConfig::default()
        },
    };

    // Spawn 15-second data-plane status heartbeat (v1 only: see `Args::modes`)
    let ctrl_hb = Arc::clone(&control);
    let started_unix = unix_now();
    let hb_release_sha = release_sha256.clone();
    let hb_state_root = state_root.clone();
    if modes.v1 {
        tokio::spawn(async move {
            let mut seq = 0u64;
            let mut tick = tokio::time::interval(Duration::from_secs(15));
            loop {
                tick.tick().await;
                seq += 1;
                let now_unix = unix_now();
                let payload = DataPlaneStatusPayload {
                    sequence: seq,
                    release_sha256: hb_release_sha.clone(),
                    process_id: std::process::id(),
                    process_started_at_unix: started_unix,
                    observed_at_unix: now_unix,
                    modes: vec!["consumer".into()],
                    reported_up: true,
                    provider_status: "disabled".into(),
                    consumer_status: "healthy".into(),
                    promotion_status: "disabled".into(),
                };
                let ok = match ctrl_hb.report_data_plane_status(&payload).await {
                    Ok(()) => true,
                    Err(err) => {
                        tracing::warn!(error = %err, "data-plane-status heartbeat failed");
                        false
                    }
                };
                write_state_json(
                    hb_state_root.as_ref(),
                    "data-plane-control-status.json",
                    &serde_json::json!({
                        "success": ok,
                        "checked_at_unix": now_unix,
                        "sequence": seq,
                        "release_sha256": hb_release_sha,
                        "process_id": std::process::id(),
                        "process_started_at_unix": started_unix,
                    }),
                );
            }
        });
    }

    // ONE machine-wide shared receive lane pool and ONE machine-wide shared fetch-send lane pool:
    // any number of files/sessions can run concurrently without batch barriers, while total
    // in-flight chunk streams stay bounded to the NAS's physical downlink/uplink capacity.
    let claim_limit = if args.max_concurrent_plans == 0 {
        1000
    } else {
        args.max_concurrent_plans.min(1000)
    };
    let concurrent_batches = args.relay_v2_concurrent_batches;
    let concurrent_fetches = args.relay_v2_concurrent_fetches;
    let recv_lane_cap = if args.max_global_lanes == 0 {
        16
    } else {
        args.max_global_lanes
    };
    let fetch_lane_cap = if args.fetch_chunk_concurrency == 0 {
        12
    } else {
        args.fetch_chunk_concurrency
    };
    let shared_recv_pool = RelayV2RecvPool::new(recv_lane_cap);
    let shared_fetch_pool = RelayV2SendPool::new(fetch_lane_cap);

    tracing::info!(
        node_id = %args.node_id,
        worker_id = %worker_id,
        output_dir = %output_dir.display(),
        provider_ca_file = ?provider_ca_file,
        control_ca_file = ?control_ca_file,
        reverse_relay_origin = ?args.reverse_relay_origin,
        volumes = runtime_cfg.volume_roots.len(),
        max_concurrent_plans = args.max_concurrent_plans,
        shared_recv_lanes = recv_lane_cap,
        shared_fetch_lanes = fetch_lane_cap,
        relay_v2_concurrent_batches = concurrent_batches,
        relay_v2_concurrent_fetches = concurrent_fetches,
        v1 = modes.v1,
        relay_v2 = modes.relay_v2,
        "fognas-consumer started"
    );

    if modes.relay_v2 && args.landing_audit_hours > 0 && !runtime_cfg.volume_roots.is_empty() {
        let ctrl = Arc::clone(&control);
        let node_id = args.node_id.clone();
        let every = Duration::from_secs(args.landing_audit_hours * 3600);
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_secs(600)).await;
            loop {
                match run_landing_audit(&ctrl, &node_id).await {
                    Ok(s) if s.unsupported => {
                        tracing::info!("control plane has no landing audit; not checking landings");
                        return;
                    }
                    Ok(s) => tracing::info!(
                        checked = s.checked,
                        missing = s.missing,
                        unknown = s.unknown,
                        removed = s.removed,
                        aborted = s.aborted,
                        "landing audit finished"
                    ),
                    Err(err) => tracing::warn!(error = %err, "landing audit failed"),
                }
                tokio::time::sleep(every).await;
            }
        });
    }

    let poll_every = Duration::from_secs(args.poll_interval_secs.max(1));
    let relay_v2_slots = (concurrent_batches > 0)
        .then(|| Arc::new(tokio::sync::Semaphore::new(concurrent_batches)));
    let relay_v2_inflight: Arc<std::sync::Mutex<HashSet<String>>> = Arc::default();
    let fetch_slots = (concurrent_fetches > 0)
        .then(|| Arc::new(tokio::sync::Semaphore::new(concurrent_fetches)));
    let fetch_roots: Arc<Vec<PathBuf>> = Arc::new(
        std::iter::once(output_dir.clone())
            .chain(runtime_cfg.volume_roots.iter().map(|(_, root)| root.clone()))
            .collect(),
    );
    loop {
        let mut drain_immediately = false;

        // 1. Poll & pipeline v2 Cut-Through Relay sessions
        if modes.relay_v2 {
            let can_claim = match &relay_v2_slots {
                None => Some(None),
                Some(sem) => Arc::clone(sem).try_acquire_owned().ok().map(Some),
            };
            if let Some(batch_slot) = can_claim {
                match control
                    .claim_pending_relay_v2(&args.node_id, &worker_id, claim_limit)
                    .await
                {
                    Ok(raw_sessions) => {
                        if raw_sessions.len() >= claim_limit {
                            drain_immediately = true;
                        }
                        let sessions: Vec<_> = {
                            let mut inflight = relay_v2_inflight.lock().unwrap();
                            raw_sessions
                                .into_iter()
                                .filter(|s| inflight.insert(s.transfer_id.clone()))
                                .collect()
                        };
                        if !sessions.is_empty() {
                            if let Some(slot) = batch_slot {
                                tracing::info!(
                                    batch_size = sessions.len(),
                                    "executing v2 cut-through relay pipeline batch"
                                );
                                let ids: Vec<String> = sessions.iter().map(|s| s.transfer_id.clone()).collect();
                                let control = Arc::clone(&control);
                                let fetcher = Arc::clone(&relay_v2_fetcher);
                                let cfg = runtime_cfg.clone();
                                let inflight = Arc::clone(&relay_v2_inflight);
                                let recv_pool = Arc::clone(&shared_recv_pool);
                                tokio::spawn(async move {
                                    let _slot = slot;
                                    match execute_relay_v2_batch_shared(
                                        sessions,
                                        control,
                                        fetcher,
                                        &cfg,
                                        Some(recv_pool),
                                        None,
                                    )
                                    .await
                                    {
                                        Ok(res) => {
                                            for r in res {
                                                tracing::info!(
                                                    transfer_id = %r.plan_id,
                                                    success = r.success,
                                                    hedged_wins = r.outcome.hedged_wins,
                                                    lanes_peak = r.outcome.active_lanes_peak,
                                                    unpacked_files = r.unpacked_files.len(),
                                                    "relay-v2 delivery finished"
                                                );
                                            }
                                        }
                                        Err(err) => tracing::error!(error = %err, "relay-v2 batch error"),
                                    }
                                    let mut inflight = inflight.lock().unwrap();
                                    for id in ids {
                                        inflight.remove(&id);
                                    }
                                });
                            } else {
                                // Unlimited concurrent sessions sharing ONE machine-wide RelayV2RecvPool
                                tracing::info!(
                                    claimed = sessions.len(),
                                    shared_recv_lanes = recv_lane_cap,
                                    "spawning concurrent relay-v2 sessions on shared downlink pool"
                                );
                                for sess in sessions {
                                    let tid = sess.transfer_id.clone();
                                    let control = Arc::clone(&control);
                                    let fetcher = Arc::clone(&relay_v2_fetcher);
                                    let cfg = runtime_cfg.clone();
                                    let inflight = Arc::clone(&relay_v2_inflight);
                                    let recv_pool = Arc::clone(&shared_recv_pool);
                                    tokio::spawn(async move {
                                        match execute_relay_v2_batch_shared(
                                            vec![sess],
                                            control,
                                            fetcher,
                                            &cfg,
                                            Some(recv_pool),
                                            None,
                                        )
                                        .await
                                        {
                                            Ok(res) => {
                                                for r in res {
                                                    tracing::info!(
                                                        transfer_id = %r.plan_id,
                                                        success = r.success,
                                                        hedged_wins = r.outcome.hedged_wins,
                                                        lanes_peak = r.outcome.active_lanes_peak,
                                                        unpacked_files = r.unpacked_files.len(),
                                                        "relay-v2 delivery finished"
                                                    );
                                                }
                                            }
                                            Err(err) => tracing::error!(transfer_id = %tid, error = %err, "relay-v2 session error"),
                                        }
                                        inflight.lock().unwrap().remove(&tid);
                                    });
                                }
                            }
                        }
                    }
                    Err(err) => tracing::debug!(error = %err, "relay-v2 poll skipped"),
                }
            } else {
                if let Err(err) = control
                    .claim_pending_relay_v2(&args.node_id, &worker_id, 0)
                    .await
                {
                    tracing::debug!(error = %err, "relay-v2 liveness poll failed");
                }
            }
        }

        // 1b. Serve fetches: push landed files to devices that asked for them
        if modes.relay_v2 {
            let fetch_claim_limit = match &fetch_slots {
                None => 1000,
                Some(sem) => sem.available_permits(),
            };
            if fetch_claim_limit > 0 {
                match control.claim_relay_v2_fetches(&args.node_id, fetch_claim_limit).await {
                    Ok(jobs) => {
                        if jobs.len() >= fetch_claim_limit {
                            drain_immediately = true;
                        }
                        for job in jobs {
                            let slot = match &fetch_slots {
                                None => None,
                                Some(sem) => match Arc::clone(sem).try_acquire_owned() {
                                    Ok(s) => Some(s),
                                    Err(_) => {
                                        let _ = control.fail_relay_v2_fetch(&job.fetch_id, "source_busy").await;
                                        continue;
                                    }
                                },
                            };
                            let control = Arc::clone(&control);
                            let fetcher = Arc::clone(&relay_v2_fetcher);
                            let roots = Arc::clone(&fetch_roots);
                            let send_pool = Arc::clone(&shared_fetch_pool);
                            tokio::spawn(async move {
                                let _slot = slot;
                                tracing::info!(fetch_id = %job.fetch_id, requester = %job.requester_node_id, size = job.size_bytes, "serving relay-v2 fetch");
                                let client_for = Arc::new(move |url: &str| fetcher.client_for(url));
                                match serve_relay_v2_fetch_shared(&control, &job, &roots, client_for, fetch_lane_cap, Some(send_pool)).await {
                                    Ok(()) => tracing::info!(fetch_id = %job.fetch_id, "relay-v2 fetch pushed"),
                                    Err(err) => tracing::warn!(fetch_id = %job.fetch_id, error = %err, "relay-v2 fetch failed"),
                                }
                            });
                        }
                    }
                    Err(err) => tracing::debug!(error = %err, "relay-v2 fetch poll skipped"),
                }
            }
        }

        if !modes.v1 {
            if args.once {
                break;
            }
            if !drain_immediately {
                tokio::time::sleep(poll_every).await;
            }
            continue;
        }

        // 2. Poll standard v1 transfer plans
        let mut poll_ok = false;
        let mut poll_plan_count = 0usize;
        let mut poll_succeeded = 0usize;
        match control
            .list_claimable_plans(&args.node_id, &worker_id, claim_limit.min(64))
            .await
        {
            Ok(plans) if !plans.is_empty() => {
                poll_ok = true;
                let mut claimed = Vec::new();
                for p in plans {
                    match control.claim_plan(&p.plan_id, &worker_id, runtime_cfg.lease_seconds).await {
                        Ok(c) => claimed.push(c),
                        Err(err) => tracing::warn!(plan_id = %p.plan_id, error = %err, "claim skipped"),
                    }
                }
                poll_plan_count = claimed.len();
                if !claimed.is_empty() {
                    tracing::info!(batch_size = claimed.len(), "executing multi-file transfer batch");
                    match execute_plans_batch(
                        claimed,
                        Arc::clone(&control),
                        Arc::clone(&fetcher),
                        &runtime_cfg,
                    )
                    .await
                    {
                        Ok(res) => {
                            for r in res {
                                if r.success {
                                    poll_succeeded += 1;
                                }
                                tracing::info!(
                                    plan_id = %r.plan_id,
                                    success = r.success,
                                    hedged_wins = r.outcome.hedged_wins,
                                    reassigned = r.outcome.reassigned_chunks,
                                    unpacked_files = r.unpacked_files.len(),
                                    "plan finished"
                                );
                            }
                        }
                        Err(err) => tracing::error!(error = %err, "batch execution error"),
                    }
                }
            }
            Ok(_) => {
                poll_ok = true;
            }
            Err(err) => tracing::warn!(error = %err, "failed to poll claimable plans"),
        }
        write_state_json(
            state_root.as_ref(),
            "consumer-control-status.json",
            &serde_json::json!({
                "success": poll_ok,
                "checked_at_unix": unix_now(),
                "plan_count": poll_plan_count,
                "succeeded_count": poll_succeeded,
                "release_sha256": release_sha256,
                "process_id": std::process::id(),
                "process_started_at_unix": started_unix,
            }),
        );

        if args.once {
            break;
        }
        tokio::time::sleep(poll_every).await;
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;

    static ENV_LOCK: Mutex<()> = Mutex::new(());

    #[test]
    fn resolves_existing_synology_consumer_env_vars() {
        let _guard = ENV_LOCK.lock().unwrap();
        let saved = [
            "VPSAGG_DATA_CA_FILE",
            "VPSAGG_DOWNLOAD_ROOT",
            "VPSAGG_DOWNLOAD_DIR",
            "SSL_CERT_FILE",
        ]
        .map(|k| (k, std::env::var(k).ok()));

        std::env::set_var("VPSAGG_DATA_CA_FILE", "/usr/local/etc/vpsaggregation-nas/provider-trust-bundle.pem");
        std::env::set_var("VPSAGG_DOWNLOAD_ROOT", "/volume1/fognas/received");
        std::env::set_var("SSL_CERT_FILE", "/usr/local/etc/vpsaggregation-nas/control-plane-ca.crt");

        assert_eq!(
            resolve_provider_ca_file(None),
            Some(PathBuf::from("/usr/local/etc/vpsaggregation-nas/provider-trust-bundle.pem"))
        );
        assert_eq!(
            resolve_output_dir(None),
            PathBuf::from("/volume1/fognas/received")
        );
        assert_eq!(
            resolve_control_ca_file(None),
            Some(PathBuf::from("/usr/local/etc/vpsaggregation-nas/control-plane-ca.crt"))
        );
        assert_eq!(
            resolve_worker_id(Some("fs-cn-synology-sa6400-consumer"), "fs-cn-synology-sa6400"),
            "fs-cn-synology-sa6400-consumer"
        );
        let all = parse_consumer_modes("v1,relay_v2").unwrap();
        assert!(all.v1 && all.relay_v2);
        let relay_only = parse_consumer_modes(" relay_v2 ").unwrap();
        assert!(!relay_only.v1 && relay_only.relay_v2);
        assert!(parse_consumer_modes("").is_err());
        assert!(parse_consumer_modes("v1,overlay").is_err());

        let digest = "7e4b23af4f17932fe2e0224fbdc966cbaf74a1de1923676a86f45cee4d529a30";
        assert_eq!(resolve_release_sha256(Some(digest)), digest);

        for (k, v) in saved {
            match v {
                Some(val) => std::env::set_var(k, val),
                None => std::env::remove_var(k),
            }
        }
    }
}
