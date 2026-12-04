//! relay-v2 fetch receiver: bring a file the storage device (NAS) holds down to this device.
//!
//! The desktop asks the control plane for a fetch, the NAS consumer pushes the landed file into
//! relay providers, and this side claims the session from `/relay-v2/pending` and pulls it with
//! the same receiver the NAS uses for uploads (`execute_relay_v2_batch`), then moves the verified
//! file into the download folder under its library name.

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use fognas_consumer::control::ControlClient;
use fognas_consumer::relay_v2::{
    execute_relay_v2_batch_with_progress, RelayV2ChunkFetcher, RelayV2ReceiveProgress,
};
use fognas_consumer::runner::ConsumerRuntimeConfig;
use fognas_proto::schema::RelayV2PendingSession;
use fognas_storage::volume::sanitize_library_filename;
use serde::{Deserialize, Serialize};
use tokio_util::sync::CancellationToken;

use crate::events::EventBus;

/// Unclaimed fetch fails on the control plane after 120 s and an unstarted one after 300 s more.
const SESSION_WAIT: Duration = Duration::from_secs(480);
const POLL_EVERY: Duration = Duration::from_secs(1);
const INCOMING_DIRNAME: &str = ".fognas-incoming";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FetchRequest {
    pub control_url: String,
    pub node_id: String,
    pub node_token: String,
    pub content_hash: String,
    pub output_dir: PathBuf,
    #[serde(default)]
    pub provider_ca_path: Option<PathBuf>,
    #[serde(default)]
    pub control_ca_path: Option<PathBuf>,
    #[serde(default)]
    pub source_node_id: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FetchSnapshot {
    pub task_id: String,
    pub fetch_id: Option<String>,
    pub content_hash: String,
    pub file_name: String,
    /// requesting | waiting_source | receiving | completed | failed | cancelled
    pub status: String,
    pub total_bytes: u64,
    pub done_bytes: u64,
    pub speed_mbps: f64,
    pub saved_path: Option<String>,
    pub error: Option<String>,
}

pub type FetchStore = Arc<Mutex<HashMap<String, FetchSnapshot>>>;

/// Several fetches may poll `/relay-v2/pending` at once; whoever claims a session parks it
/// here for the fetch it belongs to.
#[derive(Default)]
pub struct SessionRouter {
    parked: Mutex<HashMap<String, RelayV2PendingSession>>,
    receiving: Mutex<HashSet<String>>,
}

impl SessionRouter {
    fn park(&self, sessions: Vec<RelayV2PendingSession>) {
        let receiving = self.receiving.lock().unwrap();
        let mut parked = self.parked.lock().unwrap();
        if parked.len() > 64 {
            parked.clear(); // sessions of fetches this process no longer waits for
        }
        for sess in sessions {
            // A lapsed claim lease hands an in-progress session back; it is already ours.
            if receiving.contains(&sess.transfer_id) {
                continue;
            }
            match sess.fetch_id.clone() {
                Some(fid) => {
                    parked.insert(fid, sess);
                }
                None => tracing::warn!(transfer_id = %sess.transfer_id, "relay-v2 session for this device without a fetch id; ignored"),
            }
        }
    }

    fn take(&self, fetch_id: &str) -> Option<RelayV2PendingSession> {
        let sess = self.parked.lock().unwrap().remove(fetch_id)?;
        self.receiving.lock().unwrap().insert(sess.transfer_id.clone());
        Some(sess)
    }

    fn done(&self, transfer_id: &str) {
        self.receiving.lock().unwrap().remove(transfer_id);
    }
}

/// Map control-plane refusal codes to a message the desktop can show.
pub fn describe_fetch_failure(code: &str) -> String {
    match code {
        "source_relay_v2_offline" => "存储设备（NAS）的接收端离线，暂时无法下载 (source_relay_v2_offline)".into(),
        "requester_relay_v2_offline" => "本机接收端未就绪，请重试 (requester_relay_v2_offline)".into(),
        "not_landed_on_storage" => "这个文件还没有落地到存储设备 (not_landed_on_storage)".into(),
        "bundle_not_fetchable" => "这是打包的小文件合集，不能整体下载 (bundle_not_fetchable)".into(),
        "source_not_responding" | "source_did_not_start" => {
            format!("存储设备没有响应下载请求 ({code})")
        }
        "source_file_missing" => "存储设备上的文件已被移动或删除 (source_file_missing)".into(),
        "no_relay_v2_providers" => "当前没有可用的中转节点 (no_relay_v2_providers)".into(),
        other if other.starts_with("source_size_changed") => {
            format!("存储设备上的文件已被修改 ({other})")
        }
        other => other.to_string(),
    }
}

fn update(store: &FetchStore, events: Option<&EventBus>, task_id: &str, f: impl FnOnce(&mut FetchSnapshot)) {
    let snap = {
        let mut map = store.lock().unwrap();
        let Some(s) = map.get_mut(task_id) else { return };
        f(s);
        s.clone()
    };
    if let Some(ev) = events {
        ev.emit("fetch_progress", serde_json::to_value(&snap).unwrap_or_default());
    }
}

fn control_origin(control_url: &str) -> Option<String> {
    let rest = control_url.trim().strip_prefix("https://")?;
    let host = rest.split('/').next().filter(|h| !h.is_empty())?;
    Some(format!("https://{host}"))
}

/// `name.ext`, then `name (1).ext`, ... — never overwrite something already in the folder.
fn unique_destination(dir: &Path, file_name: &str) -> PathBuf {
    let first = dir.join(file_name);
    if !first.exists() {
        return first;
    }
    let (stem, ext) = match file_name.rfind('.') {
        Some(i) if i > 0 => (&file_name[..i], &file_name[i..]),
        _ => (file_name, ""),
    };
    (1..10_000)
        .map(|n| dir.join(format!("{stem} ({n}){ext}")))
        .find(|p| !p.exists())
        .unwrap_or_else(|| dir.join(format!("{stem} ({}){ext}", rand::random::<u32>())))
}

pub fn new_fetch_snapshot(content_hash: &str) -> FetchSnapshot {
    FetchSnapshot {
        task_id: format!("fetch_{:016x}", rand::random::<u64>()),
        fetch_id: None,
        content_hash: content_hash.to_string(),
        file_name: String::new(),
        status: "requesting".into(),
        total_bytes: 0,
        done_bytes: 0,
        speed_mbps: 0.0,
        saved_path: None,
        error: None,
    }
}

/// Run one fetch to completion; the snapshot `task_id` must already be in `store`.
pub async fn execute_fetch(
    req: FetchRequest,
    task_id: String,
    store: FetchStore,
    router: Arc<SessionRouter>,
    cancel: CancellationToken,
    events: Option<EventBus>,
) -> FetchSnapshot {
    let result = run_fetch(&req, &task_id, &store, &router, &cancel, events.as_ref()).await;
    update(&store, events.as_ref(), &task_id, |s| match result {
        Ok(saved) => {
            s.status = "completed".into();
            s.done_bytes = s.total_bytes;
            s.saved_path = Some(saved.to_string_lossy().to_string());
        }
        Err(_) if cancel.is_cancelled() => {
            s.status = "cancelled".into();
        }
        Err(err) => {
            s.status = "failed".into();
            s.error = Some(describe_fetch_failure(&err.to_string()));
        }
    });
    store.lock().unwrap().get(&task_id).cloned().expect("fetch snapshot registered by caller")
}

async fn run_fetch(
    req: &FetchRequest,
    task_id: &str,
    store: &FetchStore,
    router: &Arc<SessionRouter>,
    cancel: &CancellationToken,
    events: Option<&EventBus>,
) -> anyhow::Result<PathBuf> {
    let control = Arc::new(ControlClient::new(
        &req.control_url,
        &req.node_token,
        req.control_ca_path.as_deref().filter(|p| p.is_file()),
        Duration::from_secs(20),
    )?);
    let fetcher = Arc::new(
        RelayV2ChunkFetcher::new(
            req.provider_ca_path.as_deref().filter(|p| p.is_file()),
            15_000,
            Duration::from_secs(120),
        )?
        .with_reverse_relay_origin(control_origin(&req.control_url).as_deref())?,
    );
    let worker_id = format!("{}-sidecar", req.node_id);

    // The control plane only accepts the fetch once it has seen this device poll for sessions.
    control.claim_pending_relay_v2(&req.node_id, &worker_id, 0).await?;
    let fetch = control
        .request_relay_v2_fetch(&req.content_hash, req.source_node_id.as_deref())
        .await?;
    let fetch_id = fetch.fetch_id.clone();
    update(store, events, task_id, |s| {
        s.fetch_id = Some(fetch_id.clone());
        s.file_name = fetch.file_name.clone();
        s.total_bytes = fetch.size_bytes;
        s.status = "waiting_source".into();
    });

    // Wait for the source to open the relay session (it lands in our pending queue).
    let started = Instant::now();
    let mut polls = 0u32;
    let session = loop {
        if cancel.is_cancelled() {
            anyhow::bail!("cancelled");
        }
        match control.claim_pending_relay_v2(&req.node_id, &worker_id, 4).await {
            Ok(sessions) => router.park(sessions),
            Err(err) => tracing::debug!(error = %err, "relay-v2 pending poll failed"),
        }
        if let Some(sess) = router.take(&fetch_id) {
            break sess;
        }
        polls += 1;
        if polls % 3 == 0 {
            if let Ok(st) = control.get_relay_v2_fetch(&fetch_id).await {
                if st.status == "failed" {
                    anyhow::bail!("{}", st.error.unwrap_or_else(|| "fetch failed".into()));
                }
            }
        }
        if started.elapsed() > SESSION_WAIT {
            anyhow::bail!("source_did_not_start");
        }
        tokio::select! {
            _ = cancel.cancelled() => anyhow::bail!("cancelled"),
            _ = tokio::time::sleep(POLL_EVERY) => {}
        }
    };

    let transfer_id = session.transfer_id.clone();
    let file_name = session.file_name.clone();
    update(store, events, task_id, |s| s.status = "receiving".into());

    let incoming = req.output_dir.join(INCOMING_DIRNAME);
    std::fs::create_dir_all(&incoming)?;
    let mut cfg = ConsumerRuntimeConfig {
        worker_id: worker_id.clone(),
        output_dir: incoming,
        ..ConsumerRuntimeConfig::default()
    };
    cfg.scheduler_cfg.max_global_lanes = 16;
    let recv_started = Instant::now();
    let progress_store = Arc::clone(store);
    let progress_events = events.cloned();
    let progress_task = task_id.to_string();
    let on_progress: RelayV2ReceiveProgress = Arc::new(move |_tid, done| {
        let secs = recv_started.elapsed().as_secs_f64().max(0.05);
        let mbps = ((done as f64) * 8.0 / secs / 1_000_000.0 * 100.0).round() / 100.0;
        update(&progress_store, progress_events.as_ref(), &progress_task, |s| {
            s.done_bytes = done.min(s.total_bytes);
            s.speed_mbps = mbps;
        });
    });

    // The source can still give up mid-push (its failure is reported on the fetch): stop
    // waiting for chunks that will never come instead of timing out chunk by chunk.
    let watch = {
        let control = Arc::clone(&control);
        let fetch_id = fetch_id.clone();
        async move {
            loop {
                tokio::time::sleep(Duration::from_secs(3)).await;
                if let Ok(st) = control.get_relay_v2_fetch(&fetch_id).await {
                    if st.status == "failed" {
                        return st.error.unwrap_or_else(|| "fetch failed".into());
                    }
                }
            }
        }
    };

    let outcome = tokio::select! {
        res = execute_relay_v2_batch_with_progress(vec![session], Arc::clone(&control), fetcher, &cfg, Some(on_progress)) => res,
        why = watch => Err(anyhow::anyhow!(why)),
        _ = cancel.cancelled() => Err(anyhow::anyhow!("cancelled")),
    };
    router.done(&transfer_id);
    let result = outcome?
        .into_iter()
        .next()
        .ok_or_else(|| anyhow::anyhow!("relay-v2 receiver returned no result"))?;
    if !result.success {
        anyhow::bail!(
            "{}",
            result.outcome.error.clone().unwrap_or_else(|| "relay-v2 receive failed".into())
        );
    }
    let verified = result
        .landed_path
        .ok_or_else(|| anyhow::anyhow!("relay-v2 receiver did not report a file"))?;
    let fallback = req.content_hash.replace(':', "_");
    let dest = unique_destination(&req.output_dir, &sanitize_library_filename(Some(&file_name), &fallback));
    std::fs::rename(&verified, &dest)?;
    Ok(dest)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn destination_never_overwrites_and_origin_is_canonical() {
        let dir = tempfile::tempdir().unwrap();
        assert_eq!(unique_destination(dir.path(), "a.zip"), dir.path().join("a.zip"));
        std::fs::write(dir.path().join("a.zip"), b"x").unwrap();
        std::fs::write(dir.path().join("a (1).zip"), b"x").unwrap();
        assert_eq!(unique_destination(dir.path(), "a.zip"), dir.path().join("a (2).zip"));
        std::fs::write(dir.path().join("README"), b"x").unwrap();
        assert_eq!(unique_destination(dir.path(), "README"), dir.path().join("README (1)"));

        assert_eq!(control_origin("https://v.fogidc.com/api").as_deref(), Some("https://v.fogidc.com"));
        assert_eq!(control_origin("https://v.fogidc.com").as_deref(), Some("https://v.fogidc.com"));
        assert_eq!(control_origin("http://127.0.0.1:9"), None);
    }

    #[test]
    fn router_hands_each_session_to_its_fetch_once() {
        let router = SessionRouter::default();
        let mk = |tid: &str, fid: Option<&str>| RelayV2PendingSession {
            transfer_id: tid.into(),
            file_name: "a".into(),
            size_bytes: 1,
            content_hash: "sha256:00".into(),
            blake3_hash: None,
            chunk_size: 1,
            total_chunks: 1,
            target_node_id: "desk".into(),
            target_folder: None,
            is_micro_bundle: false,
            dynamic_routing: false,
            status: "claimed".into(),
            claimed_by: None,
            fetch_id: fid.map(Into::into),
            providers: vec![],
            chunk_routes: vec![],
        };
        router.park(vec![mk("r2_a", Some("f2_a")), mk("r2_b", Some("f2_b")), mk("r2_x", None)]);
        assert!(router.take("f2_x").is_none());
        assert_eq!(router.take("f2_b").unwrap().transfer_id, "r2_b");
        assert_eq!(router.take("f2_a").unwrap().transfer_id, "r2_a");
        // A lease lapse re-delivers r2_a while it is being received: not parked again
        router.park(vec![mk("r2_a", Some("f2_a"))]);
        assert!(router.take("f2_a").is_none());
        router.done("r2_a");
        router.park(vec![mk("r2_a", Some("f2_a"))]);
        assert!(router.take("f2_a").is_some());
    }

    /// NAS consumer (sender) -> 2 real providers -> desktop sidecar (receiver), via a mock CP
    /// that implements the fetch endpoints; plus the refusal path when the NAS file is gone.
    #[tokio::test(flavor = "multi_thread", worker_threads = 4)]
    async fn full_stack_fetch_nas_pushes_landed_file_to_desktop() {
        use axum::extract::{Path as AxumPath, Query, State};
        use axum::http::StatusCode;
        use axum::routing::{get, post};
        use axum::{Json, Router};
        use fognas_consumer::relay_v2_send::serve_relay_v2_fetch;
        use fognas_proto::auth::{issue_upload_token, UploadTokenParams};
        use fognas_proto::hash::DualHasher;
        use fognas_proto::schema::{
            RelayV2ChunkRoute, RelayV2CompleteRequest, RelayV2ConsumerProvider, RelayV2FetchJob,
            RelayV2FetchStatus, RelayV2InitResponse, RelayV2UploaderProvider,
        };
        use fognas_provider::catalog::FileCatalog;
        use fognas_provider::relay::CutThroughRelayStore;
        use fognas_provider::server::{build_router, ProviderState};
        use std::time::{SystemTime, UNIX_EPOCH};
        use tokio::sync::Semaphore;

        const IDS: [&str; 2] = ["fs-jp-f-1", "fs-sg-f-2"];
        const SECRETS: [&str; 2] = ["secret-jp-f", "secret-sg-f"];

        let tmp = tempfile::tempdir().unwrap();
        let nas_root = tmp.path().join("nas_volume1");
        std::fs::create_dir_all(nas_root.join("FogMaly/movies")).unwrap();
        let movie = nas_root.join("FogMaly/movies/movie.mkv");
        let movie_bytes: Vec<u8> = (0..(5 * 1024 * 1024 + 77)).map(|i| ((i * 13) % 241) as u8).collect();
        std::fs::write(&movie, &movie_bytes).unwrap();
        let movie_hash = DualHasher::hash_bytes(&movie_bytes).sha256_prefixed;
        let gone_hash = format!("sha256:{}", "ab".repeat(32));
        let desk_dir = tmp.path().join("Downloads");
        std::fs::create_dir_all(&desk_dir).unwrap();
        std::fs::write(desk_dir.join("movie.mkv"), b"older download").unwrap();

        let mut addrs = Vec::new();
        let mut prov_states = Vec::new();
        for i in 0..2 {
            let pdir = tmp.path().join(format!("prov_{i}"));
            let st = Arc::new(ProviderState {
                catalog: Arc::new(FileCatalog::new(pdir.clone()).unwrap()),
                relay: Arc::new(CutThroughRelayStore::new(pdir.join(".fognas_relay"), 32 * 1024 * 1024)),
                node_id: Some(IDS[i].into()),
                node_token: Some(SECRETS[i].into()),
                static_token: None,
                allow_unauthenticated: false,
                health_instance: None,
                peer_http: reqwest::Client::new(),
                concurrency_limit: Arc::new(Semaphore::new(64)),
                inventory_notify: None,
            });
            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            addrs.push(format!("http://{}", listener.local_addr().unwrap()));
            let router = build_router(Arc::clone(&st));
            tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
            prov_states.push(st);
        }

        #[derive(Default)]
        struct Cp {
            addrs: Vec<String>,
            paths: HashMap<String, (String, u64, String)>,
            jobs: Mutex<Vec<RelayV2FetchJob>>,
            fetches: Mutex<HashMap<String, RelayV2FetchStatus>>,
            pending: Mutex<Vec<RelayV2PendingSession>>,
            completed: Mutex<Vec<(String, RelayV2CompleteRequest)>>,
            desk_polled: Mutex<bool>,
        }
        let cp = Arc::new(Cp {
            addrs: addrs.clone(),
            paths: HashMap::from([
                (
                    movie_hash.clone(),
                    (movie.to_string_lossy().to_string(), movie_bytes.len() as u64, "movie.mkv".to_string()),
                ),
                (
                    gone_hash.clone(),
                    (nas_root.join("FogMaly/gone.iso").to_string_lossy().to_string(), 10, "gone.iso".to_string()),
                ),
            ]),
            ..Cp::default()
        });

        async fn pending(State(st): State<Arc<Cp>>, Query(q): Query<HashMap<String, String>>) -> Json<Vec<RelayV2PendingSession>> {
            *st.desk_polled.lock().unwrap() = true;
            if q.get("limit").map(String::as_str) == Some("0") {
                return Json(Vec::new());
            }
            Json(std::mem::take(&mut *st.pending.lock().unwrap()))
        }
        async fn request(State(st): State<Arc<Cp>>, Json(body): Json<serde_json::Value>) -> (StatusCode, Json<RelayV2FetchStatus>) {
            let hash = body["content_hash"].as_str().unwrap().to_string();
            assert!(*st.desk_polled.lock().unwrap(), "desktop must heartbeat before asking");
            let (path, size, name) = st.paths[&hash].clone();
            let fid = format!("f2_{}", st.fetches.lock().unwrap().len());
            let status = RelayV2FetchStatus {
                fetch_id: fid.clone(),
                status: "queued".into(),
                content_hash: hash.clone(),
                size_bytes: size,
                file_name: name.clone(),
                source_node_id: "nas".into(),
                transfer_id: None,
                bytes_transferred: 0,
                error: None,
            };
            st.fetches.lock().unwrap().insert(fid.clone(), status.clone());
            st.jobs.lock().unwrap().push(RelayV2FetchJob {
                fetch_id: fid,
                content_hash: hash,
                size_bytes: size,
                file_name: name,
                source_path: path,
                requester_node_id: "desk".into(),
            });
            (StatusCode::CREATED, Json(status))
        }
        async fn jobs(State(st): State<Arc<Cp>>) -> Json<Vec<RelayV2FetchJob>> {
            Json(std::mem::take(&mut *st.jobs.lock().unwrap()))
        }
        async fn status(State(st): State<Arc<Cp>>, AxumPath(fid): AxumPath<String>) -> Json<RelayV2FetchStatus> {
            Json(st.fetches.lock().unwrap()[&fid].clone())
        }
        async fn fail(State(st): State<Arc<Cp>>, AxumPath(fid): AxumPath<String>, Json(body): Json<serde_json::Value>) -> Json<RelayV2FetchStatus> {
            let mut map = st.fetches.lock().unwrap();
            let f = map.get_mut(&fid).unwrap();
            f.status = "failed".into();
            f.error = body["error"].as_str().map(Into::into);
            Json(f.clone())
        }
        async fn start(State(st): State<Arc<Cp>>, AxumPath(fid): AxumPath<String>, Json(body): Json<serde_json::Value>) -> (StatusCode, Json<RelayV2InitResponse>) {
            let f = st.fetches.lock().unwrap()[&fid].clone();
            let tid = format!("r2_{fid}");
            let chunk_size = body["chunk_size"].as_u64().unwrap();
            let total = f.size_bytes.div_ceil(chunk_size) as u32;
            let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_secs() as i64;
            let routes: Vec<RelayV2ChunkRoute> = (0..total)
                .map(|i| {
                    let off = u64::from(i) * chunk_size;
                    let tail = i + 1 == total;
                    RelayV2ChunkRoute {
                        chunk_index: i,
                        offset: off,
                        length: chunk_size.min(f.size_bytes - off),
                        provider_ids: if tail {
                            vec![IDS[0].into(), IDS[1].into()]
                        } else {
                            vec![IDS[(i % 2) as usize].into()]
                        },
                        tail_mirrored: tail,
                    }
                })
                .collect();
            let (mut up, mut down) = (Vec::new(), Vec::new());
            for i in 0..2 {
                let tok = |op: &str| {
                    issue_upload_token(
                        SECRETS[i].as_bytes(),
                        &UploadTokenParams {
                            provider_id: IDS[i],
                            op,
                            upload_id: &tid,
                            content_hash: &f.content_hash,
                            size_bytes: 0,
                            chunk_size: 0,
                            lane_index: 0,
                            lane_count: 0,
                            ttl_seconds: 600,
                            now_unix: now,
                        },
                    )
                    .unwrap()
                };
                let tmpl = format!("{}/agent/v2/relay/{tid}/chunks/{{chunk_index}}", st.addrs[i]);
                up.push(RelayV2UploaderProvider {
                    provider_id: IDS[i].into(),
                    put_url_template: tmpl.clone(),
                    parallelism_cap: 4,
                    relay_put_token: tok("relay_put"),
                    expires_at: None,
                });
                down.push(RelayV2ConsumerProvider {
                    provider_id: IDS[i].into(),
                    get_url_template: tmpl.clone(),
                    delete_url_template: tmpl,
                    parallelism_cap: 4,
                    relay_get_token: tok("relay_get"),
                    relay_ack_token: tok("relay_ack"),
                    expires_at: None,
                });
            }
            st.pending.lock().unwrap().push(RelayV2PendingSession {
                transfer_id: tid.clone(),
                file_name: f.file_name.clone(),
                size_bytes: f.size_bytes,
                content_hash: f.content_hash.clone(),
                blake3_hash: None,
                chunk_size,
                total_chunks: total,
                target_node_id: "desk".into(),
                target_folder: None,
                is_micro_bundle: false,
                dynamic_routing: false,
                status: "claimed".into(),
                claimed_by: None,
                fetch_id: Some(fid.clone()),
                providers: down,
                chunk_routes: routes.clone(),
            });
            if let Some(entry) = st.fetches.lock().unwrap().get_mut(&fid) {
                entry.status = "sending".into();
                entry.transfer_id = Some(tid.clone());
            }
            (
                StatusCode::CREATED,
                Json(RelayV2InitResponse {
                    transfer_id: tid,
                    mode: "relay_v2".into(),
                    file_name: f.file_name,
                    size_bytes: f.size_bytes,
                    content_hash: f.content_hash,
                    blake3_hash: None,
                    chunk_size,
                    total_chunks: total,
                    target_node_id: "desk".into(),
                    target_folder: None,
                    is_micro_bundle: false,
                    dynamic_routing: false,
                    status: "streaming".into(),
                    tail_mirrored_chunks: 1,
                    relay_chunk_ttl_seconds: Some(600),
                    providers: up,
                    chunk_routes: routes,
                }),
            )
        }
        async fn complete(State(st): State<Arc<Cp>>, AxumPath(tid): AxumPath<String>, Json(body): Json<RelayV2CompleteRequest>) -> Json<serde_json::Value> {
            st.completed.lock().unwrap().push((tid, body));
            Json(serde_json::json!({ "status": "landed" }))
        }

        let app = Router::new()
            .route("/api/desktop/relay-v2/pending", get(pending))
            .route("/api/desktop/relay-v2/fetch", post(request))
            .route("/api/desktop/relay-v2/fetch-pending", get(jobs))
            .route("/api/desktop/relay-v2/fetch/:fid", get(status))
            .route("/api/desktop/relay-v2/fetch/:fid/fail", post(fail))
            .route("/api/desktop/relay-v2/fetch/:fid/start", post(start))
            .route("/api/desktop/relay-v2/:tid/complete", post(complete))
            .with_state(Arc::clone(&cp));
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let cp_url = format!("http://{}", listener.local_addr().unwrap());
        tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });

        // NAS: serve every fetch it is handed (the real consumer loop does this on each poll).
        let nas_url = cp_url.clone();
        let roots = vec![nas_root.clone()];
        tokio::spawn(async move {
            let control = Arc::new(
                ControlClient::new(&nas_url, "nas-tok", None, Duration::from_secs(10)).unwrap(),
            );
            loop {
                for job in control.claim_relay_v2_fetches("nas", 2).await.unwrap() {
                    let client = reqwest::Client::new();
                    let _ = serve_relay_v2_fetch(&control, &job, &roots, Arc::new(move |_: &str| client.clone()), 4).await;
                }
                tokio::time::sleep(Duration::from_millis(30)).await;
            }
        });

        let store: FetchStore = Arc::default();
        let router = Arc::new(SessionRouter::default());
        let run = |hash: String| {
            let snap = new_fetch_snapshot(&hash);
            let tid = snap.task_id.clone();
            store.lock().unwrap().insert(tid.clone(), snap);
            execute_fetch(
                FetchRequest {
                    control_url: cp_url.clone(),
                    node_id: "desk".into(),
                    node_token: "desk-tok".into(),
                    content_hash: hash,
                    output_dir: desk_dir.clone(),
                    provider_ca_path: None,
                    control_ca_path: None,
                    source_node_id: None,
                },
                tid,
                Arc::clone(&store),
                Arc::clone(&router),
                CancellationToken::new(),
                None,
            )
        };

        let ok = tokio::time::timeout(Duration::from_secs(30), run(movie_hash.clone())).await.unwrap();
        assert_eq!(ok.status, "completed", "{ok:?}");
        assert_eq!(ok.done_bytes, movie_bytes.len() as u64);
        // An existing download of the same name is never overwritten
        let saved = PathBuf::from(ok.saved_path.clone().unwrap());
        assert_eq!(saved, desk_dir.join("movie (1).mkv"));
        assert_eq!(std::fs::read(&saved).unwrap(), movie_bytes);
        assert_eq!(std::fs::read(desk_dir.join("movie.mkv")).unwrap(), b"older download");
        {
            let done = cp.completed.lock().unwrap();
            assert_eq!(done.len(), 1);
            assert!(done[0].1.success);
        }
        tokio::time::sleep(Duration::from_millis(150)).await;
        for st in &prov_states {
            assert_eq!(st.relay.stats(), (0, 0), "relay RAM is released after the desktop pulled it");
        }

        let gone = tokio::time::timeout(Duration::from_secs(30), run(gone_hash)).await.unwrap();
        assert_eq!(gone.status, "failed");
        assert!(gone.error.clone().unwrap().contains("source_file_missing"), "{gone:?}");
        // The NAS refused before opening a session
        assert_eq!(cp.completed.lock().unwrap().len(), 1);
    }
}
