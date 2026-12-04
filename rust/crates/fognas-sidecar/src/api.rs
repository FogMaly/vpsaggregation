//! Loopback-only local HTTP API for Electron / Tauri UI integration.

use std::collections::HashMap;
use std::convert::Infallible;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use axum::extract::{Path, State};
use axum::http::{HeaderMap, StatusCode};
use axum::response::sse::{Event, KeepAlive, Sse};
use axum::routing::{get, post};
use axum::{Json, Router};
use fognas_proto::schema::DownloadPlan;
use futures_util::stream::{self, Stream};
use serde::{Deserialize, Serialize};
use subtle::ConstantTimeEq;
use tokio_util::sync::CancellationToken;

use crate::downloads::{
    execute_download_plans, poll_and_execute_downloads, DownloadOutcomeSummary, DownloadPollRequest,
};
use crate::events::EventBus;
use crate::fetches::{execute_fetch, new_fetch_snapshot, FetchRequest, FetchSnapshot, FetchStore, SessionRouter};
use crate::uploader::{
    execute_upload_batch_with_hooks, preview_bundle_plan, BundlePlanPreview, UploadBatchRequest,
    UploadFileSpec, UploadTaskSnapshot,
};

#[derive(Clone)]
pub struct SidecarState {
    pub auth_token: String,
    pub tasks: Arc<Mutex<HashMap<String, UploadTaskSnapshot>>>,
    pub cancel_tokens: Arc<Mutex<HashMap<String, CancellationToken>>>,
    pub events: EventBus,
    pub fetches: FetchStore,
    pub fetch_router: Arc<SessionRouter>,
}

impl SidecarState {
    pub fn new(auth_token: String) -> Self {
        Self {
            auth_token,
            tasks: Arc::new(Mutex::new(HashMap::new())),
            cancel_tokens: Arc::new(Mutex::new(HashMap::new())),
            events: EventBus::new(256),
            fetches: Arc::new(Mutex::new(HashMap::new())),
            fetch_router: Arc::new(SessionRouter::default()),
        }
    }

    fn check_auth(&self, headers: &HeaderMap) -> Result<(), StatusCode> {
        let supplied = headers
            .get("x-sidecar-token")
            .and_then(|v| v.to_str().ok())
            .unwrap_or("");
        let a = supplied.as_bytes();
        let b = self.auth_token.as_bytes();
        if a.len() == b.len() && bool::from(a.ct_eq(b)) {
            Ok(())
        } else {
            Err(StatusCode::UNAUTHORIZED)
        }
    }
}

#[derive(Debug, Deserialize)]
struct PlanBundlesReq {
    files: Vec<UploadFileSpec>,
    #[serde(default = "default_small")]
    small_file_threshold_bytes: u64,
    #[serde(default = "default_bundle")]
    target_bundle_bytes: u64,
}

#[derive(Debug, Deserialize)]
struct ExecuteDownloadsReq {
    #[serde(flatten)]
    poll: DownloadPollRequest,
    plans: Vec<DownloadPlan>,
}

fn default_small() -> u64 {
    fognas_proto::bundle::DEFAULT_SMALL_FILE_THRESHOLD
}
fn default_bundle() -> u64 {
    fognas_proto::bundle::DEFAULT_TARGET_BUNDLE_BYTES
}

#[derive(Debug, Serialize)]
struct HealthResp {
    ok: bool,
    engine: &'static str,
    version: &'static str,
    tracked_tasks: usize,
}

pub fn build_sidecar_router(state: Arc<SidecarState>) -> Router {
    Router::new()
        .route("/health", get(handle_health))
        .route("/api/v1/events", get(handle_events_sse))
        .route("/api/v1/uploads/plan-bundles", post(handle_plan_bundles))
        .route("/api/v1/uploads/batch", post(handle_upload_batch))
        .route("/api/v1/uploads/cancel/:task_id", post(handle_cancel_task))
        .route("/api/v1/downloads/poll", post(handle_downloads_poll))
        .route("/api/v1/downloads/execute", post(handle_downloads_execute))
        .route("/api/v1/fetches", get(handle_list_fetches).post(handle_fetch))
        .route("/api/v1/fetches/cancel/:task_id", post(handle_cancel_fetch))
        .route("/api/v1/tasks", get(handle_list_tasks))
        .route("/api/v1/tasks/:task_id", get(handle_get_task))
        .with_state(state)
}

async fn handle_health(State(st): State<Arc<SidecarState>>) -> Json<HealthResp> {
    let tracked = st.tasks.lock().unwrap().len();
    Json(HealthResp {
        ok: true,
        engine: "fognas-sidecar-rs",
        version: env!("CARGO_PKG_VERSION"),
        tracked_tasks: tracked,
    })
}

async fn handle_events_sse(
    State(st): State<Arc<SidecarState>>,
    headers: HeaderMap,
) -> Result<Sse<impl Stream<Item = Result<Event, Infallible>>>, StatusCode> {
    st.check_auth(&headers)?;
    let initial: Vec<UploadTaskSnapshot> = st.tasks.lock().unwrap().values().cloned().collect();
    let rx = st.events.subscribe();

    let first = stream::once(async move {
        Ok::<Event, Infallible>(
            Event::default()
                .event("snapshot")
                .data(serde_json::to_string(&initial).unwrap_or_else(|_| "[]".into())),
        )
    });
    let live = stream::unfold(rx, |mut rx| async move {
        loop {
            match rx.recv().await {
                Ok(ev) => {
                    let data = serde_json::to_string(&ev.payload).unwrap_or_else(|_| "{}".into());
                    return Some((Ok::<Event, Infallible>(Event::default().event(ev.event_type).data(data)), rx));
                }
                Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => continue,
                Err(tokio::sync::broadcast::error::RecvError::Closed) => return None,
            }
        }
    });
    Ok(Sse::new(futures_util::stream::StreamExt::chain(first, live))
        .keep_alive(KeepAlive::new().interval(Duration::from_secs(20)).text("keepalive")))
}

async fn handle_plan_bundles(
    State(st): State<Arc<SidecarState>>,
    headers: HeaderMap,
    Json(req): Json<PlanBundlesReq>,
) -> Result<Json<BundlePlanPreview>, StatusCode> {
    st.check_auth(&headers)?;
    let preview = preview_bundle_plan(
        &req.files,
        req.small_file_threshold_bytes,
        req.target_bundle_bytes,
    )
    .map_err(|_| StatusCode::BAD_REQUEST)?;
    Ok(Json(preview))
}

async fn handle_upload_batch(
    State(st): State<Arc<SidecarState>>,
    headers: HeaderMap,
    Json(req): Json<UploadBatchRequest>,
) -> Result<Json<Vec<UploadTaskSnapshot>>, StatusCode> {
    st.check_auth(&headers)?;
    let out = execute_upload_batch_with_hooks(
        req,
        Arc::clone(&st.tasks),
        Some(Arc::clone(&st.cancel_tokens)),
        Some(st.events.clone()),
    )
    .await
    .map_err(|_| StatusCode::BAD_GATEWAY)?;
    Ok(Json(out))
}

async fn handle_cancel_task(
    State(st): State<Arc<SidecarState>>,
    headers: HeaderMap,
    Path(task_id): Path<String>,
) -> Result<Json<serde_json::Value>, StatusCode> {
    st.check_auth(&headers)?;
    let cancelled = if let Some(tok) = st.cancel_tokens.lock().unwrap().remove(&task_id) {
        tok.cancel();
        st.events.emit(
            "task_cancelled",
            serde_json::json!({ "task_id": task_id }),
        );
        true
    } else {
        false
    };
    Ok(Json(serde_json::json!({ "ok": cancelled, "task_id": task_id })))
}

async fn handle_downloads_poll(
    State(st): State<Arc<SidecarState>>,
    headers: HeaderMap,
    Json(req): Json<DownloadPollRequest>,
) -> Result<Json<Vec<DownloadOutcomeSummary>>, StatusCode> {
    st.check_auth(&headers)?;
    let token = CancellationToken::new();
    let key = format!("dl_poll_{}", req.node_id);
    st.cancel_tokens.lock().unwrap().insert(key.clone(), token.clone());
    let res = poll_and_execute_downloads(req, token).await;
    st.cancel_tokens.lock().unwrap().remove(&key);
    let outcomes = res.map_err(|_| StatusCode::BAD_GATEWAY)?;
    for o in &outcomes {
        st.events
            .emit("download_done", serde_json::to_value(o).unwrap_or_default());
    }
    Ok(Json(outcomes))
}

async fn handle_downloads_execute(
    State(st): State<Arc<SidecarState>>,
    headers: HeaderMap,
    Json(req): Json<ExecuteDownloadsReq>,
) -> Result<Json<Vec<DownloadOutcomeSummary>>, StatusCode> {
    st.check_auth(&headers)?;
    let token = CancellationToken::new();
    let key = format!("dl_exec_{}", req.poll.node_id);
    st.cancel_tokens.lock().unwrap().insert(key.clone(), token.clone());
    let res = execute_download_plans(req.poll, req.plans, token).await;
    st.cancel_tokens.lock().unwrap().remove(&key);
    let outcomes = res.map_err(|_| StatusCode::BAD_GATEWAY)?;
    for o in &outcomes {
        st.events
            .emit("download_done", serde_json::to_value(o).unwrap_or_default());
    }
    Ok(Json(outcomes))
}

/// Download a file the storage device holds (relay-v2 fetch). Returns when it is saved,
/// failed or was cancelled; progress is on `GET /api/v1/fetches` and `fetch_progress` events.
async fn handle_fetch(
    State(st): State<Arc<SidecarState>>,
    headers: HeaderMap,
    Json(req): Json<FetchRequest>,
) -> Result<Json<FetchSnapshot>, StatusCode> {
    st.check_auth(&headers)?;
    let snap = new_fetch_snapshot(&req.content_hash);
    let task_id = snap.task_id.clone();
    st.fetches.lock().unwrap().insert(task_id.clone(), snap);
    let token = CancellationToken::new();
    st.cancel_tokens.lock().unwrap().insert(task_id.clone(), token.clone());
    let out = execute_fetch(
        req,
        task_id.clone(),
        Arc::clone(&st.fetches),
        Arc::clone(&st.fetch_router),
        token,
        Some(st.events.clone()),
    )
    .await;
    st.cancel_tokens.lock().unwrap().remove(&task_id);
    Ok(Json(out))
}

async fn handle_list_fetches(
    State(st): State<Arc<SidecarState>>,
    headers: HeaderMap,
) -> Result<Json<Vec<FetchSnapshot>>, StatusCode> {
    st.check_auth(&headers)?;
    Ok(Json(st.fetches.lock().unwrap().values().cloned().collect()))
}

async fn handle_cancel_fetch(
    State(st): State<Arc<SidecarState>>,
    headers: HeaderMap,
    Path(task_id): Path<String>,
) -> Result<Json<serde_json::Value>, StatusCode> {
    st.check_auth(&headers)?;
    let token = st.cancel_tokens.lock().unwrap().remove(&task_id);
    if let Some(tok) = &token {
        tok.cancel();
    }
    Ok(Json(serde_json::json!({ "ok": token.is_some(), "task_id": task_id })))
}

async fn handle_list_tasks(
    State(st): State<Arc<SidecarState>>,
    headers: HeaderMap,
) -> Result<Json<Vec<UploadTaskSnapshot>>, StatusCode> {
    st.check_auth(&headers)?;
    let list: Vec<UploadTaskSnapshot> = st.tasks.lock().unwrap().values().cloned().collect();
    Ok(Json(list))
}

async fn handle_get_task(
    State(st): State<Arc<SidecarState>>,
    headers: HeaderMap,
    Path(task_id): Path<String>,
) -> Result<Json<UploadTaskSnapshot>, StatusCode> {
    st.check_auth(&headers)?;
    let found = st
        .tasks
        .lock()
        .unwrap()
        .get(&task_id)
        .cloned()
        .ok_or(StatusCode::NOT_FOUND)?;
    Ok(Json(found))
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::extract::Path as AxumPath;
    use axum::routing::put;
    use fognas_storage::volume::PlacementMode;

    #[derive(Default)]
    struct MockRefusingControl {
        v1_hits: Mutex<u32>,
    }

    #[tokio::test]
    async fn sidecar_never_falls_back_to_v1_and_honours_already_landed() {
        let tmp = tempfile::tempdir().unwrap();
        let offline = tmp.path().join("offline.bin");
        std::fs::write(&offline, vec![0x11u8; 300 * 1024]).unwrap();
        let landed = tmp.path().join("landed.bin");
        std::fs::write(&landed, vec![0x22u8; 300 * 1024]).unwrap();

        // Mock CP: refuses one file (receiver offline), reports the other already landed,
        // and counts any call into the retired v1 upload API.
        let mock = Arc::new(MockRefusingControl::default());
        let cp = Router::new()
            .route(
                "/api/desktop/relay-v2/init",
                post(|Json(body): Json<serde_json::Value>| async move {
                    if body["file_name"].as_str().unwrap_or_default() == "offline.bin" {
                        (
                            StatusCode::CONFLICT,
                            Json(serde_json::json!({ "detail": "target_relay_v2_offline" })),
                        )
                    } else {
                        (
                            StatusCode::OK,
                            Json(serde_json::json!({
                                "already_landed": true,
                                "mode": "relay_v2",
                                "status": "landed",
                                "content_hash": body["content_hash"],
                            })),
                        )
                    }
                }),
            )
            .route(
                "/api/desktop/uploads/init",
                post(|State(m): State<Arc<MockRefusingControl>>| async move {
                    *m.v1_hits.lock().unwrap() += 1;
                    StatusCode::GONE
                }),
            )
            .with_state(Arc::clone(&mock));
        let cp_listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let cp_addr = cp_listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(cp_listener, cp).await.unwrap();
        });

        let sidecar_state = Arc::new(SidecarState::new("sidecar-test-tok".into()));
        let sc_listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let sc_addr = sc_listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(sc_listener, build_sidecar_router(sidecar_state))
                .await
                .unwrap();
        });

        let batch_req = UploadBatchRequest {
            control_url: format!("http://{cp_addr}"),
            node_token: "desktop-tok".into(),
            target_node_id: "fs-cn-synology-sa6400".into(),
            provider_ca_path: None,
            enable_micro_bundles: false,
            small_file_threshold_bytes: 2 * 1024 * 1024,
            target_bundle_bytes: 16 * 1024 * 1024,
            max_concurrent_uploads: 2,
            chunk_concurrency_per_file: 2,
            files: vec![
                UploadFileSpec {
                    local_path: offline,
                    rel_path: "offline.bin".into(),
                    target_folder: None,
                    target_volume: None,
                    target_account: None,
                },
                UploadFileSpec {
                    local_path: landed,
                    rel_path: "landed.bin".into(),
                    target_folder: None,
                    target_volume: None,
                    target_account: None,
                },
            ],
        };
        let resp = reqwest::Client::new()
            .post(format!("http://{sc_addr}/api/v1/uploads/batch"))
            .header("x-sidecar-token", "sidecar-test-tok")
            .json(&batch_req)
            .send()
            .await
            .unwrap();
        assert_eq!(resp.status(), StatusCode::OK);
        let snaps: Vec<UploadTaskSnapshot> = resp.json().await.unwrap();
        assert_eq!(snaps.len(), 2);

        let refused = snaps.iter().find(|s| s.display_name == "offline.bin").unwrap();
        assert_eq!(refused.status, "failed");
        assert!(
            refused.error.as_deref().unwrap_or_default().contains("target_relay_v2_offline"),
            "refusal reason must reach the user: {:?}",
            refused.error
        );

        let instant = snaps.iter().find(|s| s.display_name == "landed.bin").unwrap();
        assert_eq!(instant.status, "completed");
        assert_eq!(instant.mode.as_deref(), Some("relay_v2:instant"));

        assert_eq!(*mock.v1_hits.lock().unwrap(), 0, "the retired v1 upload API must never be called");
    }

    #[tokio::test]
    async fn full_stack_live_relay_v2_cut_through_sidecar_two_providers_and_nas_consumer() {
        use fognas_consumer::control::ControlClient;
        use fognas_consumer::relay_v2::{execute_relay_v2_batch, RelayV2ChunkFetcher};
        use fognas_consumer::runner::ConsumerRuntimeConfig;
        use fognas_proto::auth::{issue_upload_token, UploadTokenParams};
        use fognas_proto::schema::{
            RelayV2ChunkRoute, RelayV2CompleteRequest, RelayV2ConsumerProvider,
            RelayV2InitResponse, RelayV2PendingSession, RelayV2UploaderProvider,
        };
        use fognas_provider::catalog::FileCatalog;
        use fognas_provider::relay::CutThroughRelayStore;
        use fognas_provider::server::{build_router, ProviderState};
        use fognas_scheduler::SchedulerConfig;
        use std::time::{Duration, SystemTime, UNIX_EPOCH};
        use tokio::sync::Semaphore;

        let tmp = tempfile::tempdir().unwrap();
        let src = tmp.path().join("desktop_src");
        std::fs::create_dir_all(src.join("notes")).unwrap();
        let nas_vol3 = tmp.path().join("nas_volume3");
        std::fs::create_dir_all(&nas_vol3).unwrap();

        let big_file = src.join("clip-4k.bin");
        let big_bytes: Vec<u8> = (0..(3 * 1024 * 1024)).map(|i| ((i * 31) % 251) as u8).collect();
        std::fs::write(&big_file, &big_bytes).unwrap();
        let n1 = src.join("notes/plan.md");
        let n1_bytes = b"# FogNAS v2 Cut-Through\n".repeat(120);
        std::fs::write(&n1, &n1_bytes).unwrap();
        let n2 = src.join("notes/img.jpg");
        let n2_bytes = vec![0xFF, 0xD8, 0xFF, 0xE0, 42, 43, 44, 45];
        std::fs::write(&n2, &n2_bytes).unwrap();

        // 1. Spawn 2 REAL fognas-provider servers!
        let mut prov_addrs = Vec::new();
        let mut prov_states = Vec::new();
        let prov_ids = ["fs-jp-r2-1", "fs-sg-r2-2"];
        let prov_secrets = ["secret-jp-r2", "secret-sg-r2"];

        for i in 0..2 {
            let pdir = tmp.path().join(format!("prov_{i}"));
            let st = Arc::new(ProviderState {
                catalog: Arc::new(FileCatalog::new(pdir.clone()).unwrap()),
                relay: Arc::new(CutThroughRelayStore::new(
                    pdir.join(".fognas_relay"),
                    32 * 1024 * 1024,
                )),
                node_id: Some(prov_ids[i].into()),
                node_token: Some(prov_secrets[i].into()),
                static_token: None,
                allow_unauthenticated: false,
                health_instance: None,
                peer_http: reqwest::Client::new(),
                concurrency_limit: Arc::new(Semaphore::new(64)),
                inventory_notify: None,
            });
            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            let router = build_router(Arc::clone(&st));
            tokio::spawn(async move {
                axum::serve(listener, router).await.unwrap();
            });
            prov_addrs.push(format!("http://{addr}"));
            prov_states.push(st);
        }

        // 2. Spawn live v2 Control Plane coordinator connecting Sidecar & Consumer
        #[derive(Default)]
        struct LiveR2Cp {
            pending: Mutex<Vec<RelayV2PendingSession>>,
            completed: Mutex<Vec<(String, RelayV2CompleteRequest)>>,
            counter: Mutex<u32>,
            prov_addrs: Vec<String>,
        }
        let cp_state = Arc::new(LiveR2Cp {
            prov_addrs: prov_addrs.clone(),
            ..LiveR2Cp::default()
        });
        let cp_router = Router::new()
            .route(
                "/api/desktop/relay-v2/init",
                post(
                    |State(st): State<Arc<LiveR2Cp>>, Json(body): Json<serde_json::Value>| async move {
                        let mut ctr = st.counter.lock().unwrap();
                        *ctr += 1;
                        let tid = format!("r2_live_{:04}", *ctr);
                        drop(ctr);

                        let file_name = body["file_name"].as_str().unwrap().to_string();
                        let size_bytes = body["size_bytes"].as_u64().unwrap();
                        let content_hash = body["content_hash"].as_str().unwrap().to_string();
                        let blake3_hash = body["blake3_hash"].as_str().map(ToOwned::to_owned);
                        let target_node_id = body["target_node_id"].as_str().unwrap().to_string();
                        let target_folder = body["target_folder"].as_str().map(ToOwned::to_owned);
                        let is_micro_bundle = body["is_micro_bundle"].as_bool().unwrap_or(false);
                        let chunk_size = 512 * 1024u64;
                        let total_chunks = size_bytes.div_ceil(chunk_size).max(1) as u32;
                        let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_secs() as i64;

                        let mut routes = Vec::new();
                        for idx in 0..total_chunks {
                            let off = (idx as u64) * chunk_size;
                            let len = chunk_size.min(size_bytes - off);
                            let p_primary = if idx % 2 == 0 { "fs-jp-r2-1" } else { "fs-sg-r2-2" };
                            let is_tail = total_chunks >= 2 && idx == total_chunks - 1;
                            let pids = if is_tail {
                                vec!["fs-jp-r2-1".into(), "fs-sg-r2-2".into()]
                            } else {
                                vec![p_primary.into()]
                            };
                            routes.push(RelayV2ChunkRoute {
                                chunk_index: idx,
                                offset: off,
                                length: len,
                                provider_ids: pids,
                                tail_mirrored: is_tail,
                            });
                        }

                        let mut up_provs = Vec::new();
                        let mut cons_provs = Vec::new();
                        for (i, (pid, sec)) in [("fs-jp-r2-1", "secret-jp-r2"), ("fs-sg-r2-2", "secret-sg-r2")]
                            .into_iter()
                            .enumerate()
                        {
                            let base = &st.prov_addrs[i];
                            let mk = |op: &str| {
                                issue_upload_token(
                                    sec.as_bytes(),
                                    &UploadTokenParams {
                                        provider_id: pid,
                                        op,
                                        upload_id: &tid,
                                        content_hash: &content_hash,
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
                            let tmpl = format!("{base}/agent/v2/relay/{tid}/chunks/{{chunk_index}}");
                            up_provs.push(RelayV2UploaderProvider {
                                provider_id: pid.into(),
                                put_url_template: tmpl.clone(),
                                parallelism_cap: 4,
                                relay_put_token: mk("relay_put"),
                                expires_at: None,
                            });
                            cons_provs.push(RelayV2ConsumerProvider {
                                provider_id: pid.into(),
                                get_url_template: tmpl.clone(),
                                delete_url_template: tmpl,
                                parallelism_cap: 4,
                                relay_get_token: mk("relay_get"),
                                relay_ack_token: mk("relay_ack"),
                                expires_at: None,
                            });
                        }

                        st.pending.lock().unwrap().push(RelayV2PendingSession {
                            transfer_id: tid.clone(),
                            file_name: file_name.clone(),
                            size_bytes,
                            content_hash: content_hash.clone(),
                            blake3_hash: blake3_hash.clone(),
                            chunk_size,
                            total_chunks,
                            target_node_id: target_node_id.clone(),
                            target_folder: target_folder.clone(),
                            is_micro_bundle,
                            dynamic_routing: false,
                            status: "claimed".into(),
                            claimed_by: Some("nas-rs:live".into()),
                            fetch_id: None,
                            providers: cons_provs,
                            chunk_routes: routes.clone(),
                        });

                        (
                            StatusCode::CREATED,
                            Json(RelayV2InitResponse {
                                transfer_id: tid,
                                mode: "relay_v2".into(),
                                file_name,
                                size_bytes,
                                content_hash,
                                blake3_hash,
                                chunk_size,
                                total_chunks,
                                target_node_id,
                                target_folder,
                                is_micro_bundle,
                                dynamic_routing: false,
                                status: "streaming".into(),
                                tail_mirrored_chunks: if total_chunks >= 2 { 1 } else { 0 },
                                relay_chunk_ttl_seconds: Some(600),
                                providers: up_provs,
                                chunk_routes: routes,
                            }),
                        )
                    },
                ),
            )
            .route(
                "/api/desktop/relay-v2/pending",
                get(|State(st): State<Arc<LiveR2Cp>>| async move {
                    let drained = std::mem::take(&mut *st.pending.lock().unwrap());
                    Json(drained)
                }),
            )
            .route(
                "/api/desktop/relay-v2/:tid/complete",
                post(
                    |State(st): State<Arc<LiveR2Cp>>,
                     AxumPath(tid): AxumPath<String>,
                     Json(body): Json<RelayV2CompleteRequest>| async move {
                        st.completed.lock().unwrap().push((tid, body));
                        Json(serde_json::json!({ "status": "landed" }))
                    },
                ),
            )
            .route(
                "/api/desktop/relay-v2/:tid",
                get(
                    |State(st): State<Arc<LiveR2Cp>>, AxumPath(tid): AxumPath<String>| async move {
                        // Sidecar only reports success once the NAS has confirmed landing
                        let done = st.completed.lock().unwrap();
                        let status = match done.iter().find(|(t, _)| *t == tid) {
                            Some((_, req)) if req.success => "landed",
                            Some(_) => "failed",
                            None => "claimed",
                        };
                        Json(serde_json::json!({ "transfer_id": tid, "status": status }))
                    },
                ),
            )
            .with_state(Arc::clone(&cp_state));

        let cp_listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let cp_addr = cp_listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(cp_listener, cp_router).await.unwrap();
        });
        let cp_url = format!("http://{cp_addr}");

        // 3. Launch NAS Consumer polling task CONCURRENTLY with Desktop Sidecar upload!
        let cp_url_nas = cp_url.clone();
        let nas_vol_clone = nas_vol3.clone();
        let nas_fallback = tmp.path().join("nas_fallback");
        let nas_task = tokio::spawn(async move {
            let control = Arc::new(
                ControlClient::new(&cp_url_nas, "nas-tok", None, Duration::from_secs(10)).unwrap(),
            );
            let r2_fetcher = Arc::new(
                RelayV2ChunkFetcher::new(None, 5_000, Duration::from_secs(30)).unwrap(),
            );
            let cfg = ConsumerRuntimeConfig {
                worker_id: "nas-rs:live".into(),
                output_dir: nas_fallback,
                volume_roots: vec![("volume3".into(), nas_vol_clone)],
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
            let mut total_done = 0usize;
            while total_done < 2 {
                let sessions = control
                    .claim_pending_relay_v2("fs-cn-synology-sa6400", "nas-rs:live", 4)
                    .await
                    .unwrap();
                if sessions.is_empty() {
                    tokio::time::sleep(Duration::from_millis(20)).await;
                    continue;
                }
                let res = execute_relay_v2_batch(
                    sessions,
                    Arc::clone(&control),
                    Arc::clone(&r2_fetcher),
                    &cfg,
                )
                .await
                .unwrap();
                assert!(res.iter().all(|r| r.success));
                total_done += res.len();
            }
        });

        // 4. Desktop Sidecar packs small files + streams everything via relay_v2!
        let task_store = Arc::new(Mutex::new(HashMap::new()));
        let snaps = crate::uploader::execute_upload_batch(
            UploadBatchRequest {
                control_url: cp_url,
                node_token: "desktop-tok".into(),
                target_node_id: "fs-cn-synology-sa6400".into(),
                provider_ca_path: None,
                enable_micro_bundles: true,
                small_file_threshold_bytes: 2 * 1024 * 1024,
                target_bundle_bytes: 16 * 1024 * 1024,
                max_concurrent_uploads: 4,
                chunk_concurrency_per_file: 4,
                files: vec![
                    UploadFileSpec {
                        local_path: big_file,
                        rel_path: "clip-4k.bin".into(),
                        target_folder: Some("volume3/FogMaly/影视".into()),
                        target_volume: Some("volume3".into()),
                        target_account: Some("FogMaly".into()),
                    },
                    UploadFileSpec {
                        local_path: n1,
                        rel_path: "notes/plan.md".into(),
                        target_folder: Some("volume3/FogMaly".into()),
                        target_volume: Some("volume3".into()),
                        target_account: Some("FogMaly".into()),
                    },
                    UploadFileSpec {
                        local_path: n2,
                        rel_path: "notes/img.jpg".into(),
                        target_folder: Some("volume3/FogMaly".into()),
                        target_volume: Some("volume3".into()),
                        target_account: Some("FogMaly".into()),
                    },
                ],
            },
            task_store,
        )
        .await
        .unwrap();

        assert_eq!(snaps.len(), 2);
        assert!(snaps.iter().all(|s| s.status == "completed" && s.mode.as_deref() == Some("relay_v2")));

        // Wait for concurrent NAS consumer to finish landing & unpacking
        tokio::time::timeout(Duration::from_secs(15), nas_task)
            .await
            .unwrap()
            .unwrap();

        // 5. Verify byte-for-byte landing of BOTH regular 3 MiB file AND unpacked FGMB files!
        assert_eq!(
            std::fs::read(nas_vol3.join("FogMaly/影视/clip-4k.bin")).unwrap(),
            big_bytes
        );
        assert_eq!(
            std::fs::read(nas_vol3.join("FogMaly/notes/plan.md")).unwrap(),
            n1_bytes
        );
        assert_eq!(
            std::fs::read(nas_vol3.join("FogMaly/notes/img.jpg")).unwrap(),
            n2_bytes
        );
        assert_eq!(cp_state.completed.lock().unwrap().len(), 2);

        // 6. Wait briefly for fire-and-forget DELETE evictions and confirm BOTH VPS RAM caches == 0!
        tokio::time::sleep(Duration::from_millis(120)).await;
        for (idx, st) in prov_states.iter().enumerate() {
            assert_eq!(
                st.relay.stats(),
                (0, 0),
                "VPS provider {idx} RAM ring must be evicted back to 0 bytes after delivery"
            );
        }
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 4)]
    async fn full_stack_dynamic_relay_v2_work_stealing_beats_slow_provider() {
        use axum::extract::Query;
        use fognas_consumer::control::ControlClient;
        use fognas_consumer::relay_v2::{execute_relay_v2_batch, RelayV2ChunkFetcher};
        use fognas_consumer::runner::ConsumerRuntimeConfig;
        use fognas_proto::auth::{issue_upload_token, UploadTokenParams};
        use fognas_proto::schema::{
            RelayV2ChunkRoute, RelayV2ChunksReadyRequest, RelayV2ChunksReadyResponse,
            RelayV2CompleteRequest, RelayV2ConsumerProvider, RelayV2InitResponse,
            RelayV2PendingSession, RelayV2ReadyChunk, RelayV2UploaderProvider,
        };
        use fognas_provider::catalog::FileCatalog;
        use fognas_provider::relay::CutThroughRelayStore;
        use fognas_provider::server::{build_router, ProviderState};
        use fognas_scheduler::SchedulerConfig;
        use std::time::{Duration, SystemTime, UNIX_EPOCH};
        use tokio::sync::Semaphore;

        let tmp = tempfile::tempdir().unwrap();
        let src_file = tmp.path().join("dynamic-5mb.bin");
        let file_bytes: Vec<u8> = (0..(5 * 1024 * 1024)).map(|i| ((i * 29 + 7) % 251) as u8).collect();
        std::fs::write(&src_file, &file_bytes).unwrap();
        let nas_vol3 = tmp.path().join("nas_vol3");
        std::fs::create_dir_all(&nas_vol3).unwrap();

        // 1. Spawn 2 REAL fognas-provider servers: p0 is fast (0ms), p1 has a 350ms PUT lag proxy
        let prov_ids = ["fs-jp-fast", "fs-kr-slow"];
        let prov_secrets = ["secret-jp-fast", "secret-kr-slow"];
        let mut prov_addrs = Vec::new();
        let mut prov_states = Vec::new();

        for i in 0..2 {
            let pdir = tmp.path().join(format!("dyn_prov_{i}"));
            let st = Arc::new(ProviderState {
                catalog: Arc::new(FileCatalog::new(pdir.clone()).unwrap()),
                relay: Arc::new(CutThroughRelayStore::new(
                    pdir.join(".fognas_relay"),
                    32 * 1024 * 1024,
                )),
                node_id: Some(prov_ids[i].into()),
                node_token: Some(prov_secrets[i].into()),
                static_token: None,
                allow_unauthenticated: false,
                health_instance: None,
                peer_http: reqwest::Client::new(),
                concurrency_limit: Arc::new(Semaphore::new(64)),
                inventory_notify: None,
            });
            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let real_addr = listener.local_addr().unwrap();
            let router = build_router(Arc::clone(&st));
            tokio::spawn(async move {
                axum::serve(listener, router).await.unwrap();
            });
            prov_states.push(st);

            if i == 0 {
                prov_addrs.push(format!("http://{real_addr}"));
            } else {
                // Wrap slow provider in a latency-injecting middleware for PUT requests
                let target = format!("http://{real_addr}");
                let proxy_http = reqwest::Client::new();
                let slow_router = Router::new()
                    .route(
                        "/agent/v2/relay/:tid/chunks/:idx",
                        put({
                            let target = target.clone();
                            let client = proxy_http.clone();
                            move |AxumPath((tid, idx)): AxumPath<(String, u32)>,
                                  headers: HeaderMap,
                                  body: axum::body::Bytes| {
                                let target = target.clone();
                                let client = client.clone();
                                async move {
                                    tokio::time::sleep(Duration::from_millis(350)).await;
                                    let mut req = client
                                        .put(format!("{target}/agent/v2/relay/{tid}/chunks/{idx}"))
                                        .body(body);
                                    for name in ["authorization", "x-chunk-sha256", "x-fognas-blake3", "x-relay-ttl-seconds"] {
                                        if let Some(v) = headers.get(name) {
                                            req = req.header(name, v);
                                        }
                                    }
                                    let resp = req.send().await.unwrap();
                                    let st = StatusCode::from_u16(resp.status().as_u16()).unwrap();
                                    let bytes = resp.bytes().await.unwrap();
                                    (st, bytes)
                                }
                            }
                        })
                        .get({
                            let target = target.clone();
                            let client = proxy_http.clone();
                            move |AxumPath((tid, idx)): AxumPath<(String, u32)>,
                                  headers: HeaderMap| {
                                let target = target.clone();
                                let client = client.clone();
                                async move {
                                    let mut req = client.get(format!("{target}/agent/v2/relay/{tid}/chunks/{idx}?wait_ms=2000"));
                                    if let Some(v) = headers.get("authorization") {
                                        req = req.header("authorization", v);
                                    }
                                    let resp = req.send().await.unwrap();
                                    let st = StatusCode::from_u16(resp.status().as_u16()).unwrap();
                                    let mut out_headers = HeaderMap::new();
                                    for name in ["x-chunk-sha256", "x-fognas-blake3"] {
                                        if let Some(v) = resp.headers().get(name) {
                                            out_headers.insert(name, v.clone());
                                        }
                                    }
                                    let bytes = resp.bytes().await.unwrap();
                                    (st, out_headers, bytes)
                                }
                            }
                        })
                        .delete({
                            let target = target.clone();
                            let client = proxy_http.clone();
                            move |AxumPath((tid, idx)): AxumPath<(String, u32)>,
                                  headers: HeaderMap| {
                                let target = target.clone();
                                let client = client.clone();
                                async move {
                                    let mut req = client.delete(format!("{target}/agent/v2/relay/{tid}/chunks/{idx}"));
                                    if let Some(v) = headers.get("authorization") {
                                        req = req.header("authorization", v);
                                    }
                                    let resp = req.send().await.unwrap();
                                    StatusCode::from_u16(resp.status().as_u16()).unwrap()
                                }
                            }
                        }),
                    );
                let pl = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
                let paddr = pl.local_addr().unwrap();
                tokio::spawn(async move {
                    axum::serve(pl, slow_router).await.unwrap();
                });
                prov_addrs.push(format!("http://{paddr}"));
            }
        }

        // 2. Mock CP supporting dynamic_routing + POST/GET /chunks-ready
        #[derive(Default)]
        struct DynCp {
            prov_addrs: Vec<String>,
            pending: Mutex<Vec<RelayV2PendingSession>>,
            ready_log: Mutex<HashMap<String, (Vec<RelayV2ReadyChunk>, bool)>>,
            completed: Mutex<Vec<(String, RelayV2CompleteRequest)>>,
            uploader_stats: Mutex<HashMap<String, fognas_proto::schema::RelayV2ProviderStat>>,
        }
        let cp_state = Arc::new(DynCp {
            prov_addrs: prov_addrs.clone(),
            ..DynCp::default()
        });

        let cp_router = Router::new()
            .route(
                "/api/desktop/relay-v2/init",
                post(|State(st): State<Arc<DynCp>>, Json(body): Json<serde_json::Value>| async move {
                    let tid = "r2_dyn_test_001".to_string();
                    let file_name = body["file_name"].as_str().unwrap().to_string();
                    let size_bytes = body["size_bytes"].as_u64().unwrap();
                    let content_hash = body["content_hash"].as_str().unwrap().to_string();
                    let blake3_hash = body["blake3_hash"].as_str().map(ToOwned::to_owned);
                    let target_node_id = body["target_node_id"].as_str().unwrap().to_string();
                    let target_folder = body["target_folder"].as_str().map(ToOwned::to_owned);
                    let dyn_enabled = body["dynamic_routing"].as_bool().unwrap_or(false);
                    assert!(dyn_enabled, "sidecar must request dynamic_routing=true");

                    let chunk_size = 256 * 1024u64; // 20 chunks for 5 MiB
                    let total_chunks = size_bytes.div_ceil(chunk_size).max(1) as u32;
                    let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_secs() as i64;

                    let routes: Vec<RelayV2ChunkRoute> = (0..total_chunks)
                        .map(|idx| {
                            let off = u64::from(idx) * chunk_size;
                            let len = chunk_size.min(size_bytes - off);
                            let is_tail = idx + 2 >= total_chunks;
                            RelayV2ChunkRoute {
                                chunk_index: idx,
                                offset: off,
                                length: len,
                                provider_ids: if is_tail {
                                    vec!["fs-jp-fast".into(), "fs-kr-slow".into()]
                                } else {
                                    vec![if idx % 2 == 0 { "fs-jp-fast".into() } else { "fs-kr-slow".into() }]
                                },
                                tail_mirrored: is_tail,
                            }
                        })
                        .collect();

                    let mut up_provs = Vec::new();
                    let mut cons_provs = Vec::new();
                    for (i, (pid, sec)) in [("fs-jp-fast", "secret-jp-fast"), ("fs-kr-slow", "secret-kr-slow")]
                        .into_iter()
                        .enumerate()
                    {
                        let base = &st.prov_addrs[i];
                        let mk = |op: &str| {
                            issue_upload_token(
                                sec.as_bytes(),
                                &UploadTokenParams {
                                    provider_id: pid,
                                    op,
                                    upload_id: &tid,
                                    content_hash: &content_hash,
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
                        let tmpl = format!("{base}/agent/v2/relay/{tid}/chunks/{{chunk_index}}");
                        up_provs.push(RelayV2UploaderProvider {
                            provider_id: pid.into(),
                            put_url_template: tmpl.clone(),
                            parallelism_cap: 4,
                            relay_put_token: mk("relay_put"),
                            expires_at: None,
                        });
                        cons_provs.push(RelayV2ConsumerProvider {
                            provider_id: pid.into(),
                            get_url_template: tmpl.clone(),
                            delete_url_template: tmpl,
                            parallelism_cap: 4,
                            relay_get_token: mk("relay_get"),
                            relay_ack_token: mk("relay_ack"),
                            expires_at: None,
                        });
                    }

                    st.ready_log.lock().unwrap().insert(tid.clone(), (Vec::new(), false));
                    st.pending.lock().unwrap().push(RelayV2PendingSession {
                        transfer_id: tid.clone(),
                        file_name: file_name.clone(),
                        size_bytes,
                        content_hash: content_hash.clone(),
                        blake3_hash: blake3_hash.clone(),
                        chunk_size,
                        total_chunks,
                        target_node_id: target_node_id.clone(),
                        target_folder: target_folder.clone(),
                        is_micro_bundle: false,
                        dynamic_routing: true,
                        status: "claimed".into(),
                        claimed_by: Some("nas-rs:dyn".into()),
                        fetch_id: None,
                        providers: cons_provs,
                        chunk_routes: routes.clone(),
                    });

                    (
                        StatusCode::CREATED,
                        Json(RelayV2InitResponse {
                            transfer_id: tid,
                            mode: "relay_v2".into(),
                            file_name,
                            size_bytes,
                            content_hash,
                            blake3_hash,
                            chunk_size,
                            total_chunks,
                            target_node_id,
                            target_folder,
                            is_micro_bundle: false,
                            dynamic_routing: true,
                            status: "streaming".into(),
                            tail_mirrored_chunks: 2,
                            relay_chunk_ttl_seconds: Some(600),
                            providers: up_provs,
                            chunk_routes: routes,
                        }),
                    )
                }),
            )
            .route(
                "/api/desktop/relay-v2/pending",
                get(|State(st): State<Arc<DynCp>>| async move {
                    Json(std::mem::take(&mut *st.pending.lock().unwrap()))
                }),
            )
            .route(
                "/api/desktop/relay-v2/:tid/chunks-ready",
                post(
                    |State(st): State<Arc<DynCp>>,
                     AxumPath(tid): AxumPath<String>,
                     Json(body): Json<RelayV2ChunksReadyRequest>| async move {
                        let mut map = st.ready_log.lock().unwrap();
                        let entry = map.entry(tid.clone()).or_default();
                        for c in body.chunks {
                            if !entry.0.contains(&c) {
                                entry.0.push(c);
                            }
                        }
                        if body.uploader_done {
                            entry.1 = true;
                        }
                        if !body.provider_stats.is_empty() {
                            *st.uploader_stats.lock().unwrap() = body.provider_stats;
                        }
                        Json(serde_json::json!({
                            "transfer_id": tid,
                            "ready_count": entry.0.len(),
                            "uploader_done": entry.1,
                        }))
                    },
                )
                .get(
                    |State(st): State<Arc<DynCp>>,
                     AxumPath(tid): AxumPath<String>,
                     Query(q): Query<HashMap<String, String>>| async move {
                        let after = q.get("after").and_then(|s| s.parse::<usize>().ok()).unwrap_or(0);
                        let map = st.ready_log.lock().unwrap();
                        let (list, done) = map.get(&tid).cloned().unwrap_or_default();
                        let sliced = list.get(after..).unwrap_or(&[]).to_vec();
                        Json(RelayV2ChunksReadyResponse {
                            transfer_id: tid,
                            status: "claimed".into(),
                            cursor: list.len(),
                            uploader_done: done,
                            chunks: sliced,
                        })
                    },
                ),
            )
            .route(
                "/api/desktop/relay-v2/:tid/complete",
                post(
                    |State(st): State<Arc<DynCp>>,
                     AxumPath(tid): AxumPath<String>,
                     Json(body): Json<RelayV2CompleteRequest>| async move {
                        st.completed.lock().unwrap().push((tid, body));
                        Json(serde_json::json!({ "status": "landed" }))
                    },
                ),
            )
            .route(
                "/api/desktop/relay-v2/:tid",
                get(|State(st): State<Arc<DynCp>>, AxumPath(tid): AxumPath<String>| async move {
                    let done = st.completed.lock().unwrap();
                    let status = match done.iter().find(|(t, _)| *t == tid) {
                        Some((_, req)) if req.success => "landed",
                        Some(_) => "failed",
                        None => "claimed",
                    };
                    Json(serde_json::json!({ "transfer_id": tid, "status": status }))
                }),
            )
            .with_state(Arc::clone(&cp_state));

        let cp_listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let cp_url = format!("http://{}", cp_listener.local_addr().unwrap());
        tokio::spawn(async move { axum::serve(cp_listener, cp_router).await.unwrap() });

        // 3. Concurrent NAS consumer pulling via dynamic receiver
        let nas_cp = cp_url.clone();
        let nas_vol = nas_vol3.clone();
        let nas_fb = tmp.path().join("nas_dyn_fb");
        let nas_task = tokio::spawn(async move {
            let control = Arc::new(ControlClient::new(&nas_cp, "nas-tok", None, Duration::from_secs(10)).unwrap());
            let fetcher = Arc::new(RelayV2ChunkFetcher::new(None, 5_000, Duration::from_secs(30)).unwrap());
            let cfg = ConsumerRuntimeConfig {
                worker_id: "nas-rs:dyn".into(),
                output_dir: nas_fb,
                volume_roots: vec![("volume3".into(), nas_vol)],
                default_volume: Some("volume3".into()),
                default_account: "FogMaly".into(),
                placement_mode: PlacementMode::Move,
                file_mode: Some(0o664),
                dir_mode: Some(0o775),
                owner_ids: None,
                reserve_bytes: 0,
                lease_seconds: 60,
                scheduler_cfg: SchedulerConfig {
                    max_global_lanes: 16,
                    ..SchedulerConfig::default()
                },
            };
            loop {
                let sessions = control.claim_pending_relay_v2("fs-cn-synology-sa6400", "nas-rs:dyn", 4).await.unwrap();
                if sessions.is_empty() {
                    tokio::time::sleep(Duration::from_millis(20)).await;
                    continue;
                }
                let res = execute_relay_v2_batch(sessions, Arc::clone(&control), Arc::clone(&fetcher), &cfg)
                    .await
                    .unwrap();
                assert_eq!(res.len(), 1);
                assert!(res[0].success, "dynamic receive failed: {:?}", res[0].outcome.error);
                break;
            }
        });

        // 4. Desktop sidecar uploads using dynamic work-stealing
        let task_store = Arc::new(Mutex::new(HashMap::new()));
        let snaps = crate::uploader::execute_upload_batch(
            UploadBatchRequest {
                control_url: cp_url,
                node_token: "desk-tok".into(),
                target_node_id: "fs-cn-synology-sa6400".into(),
                provider_ca_path: None,
                enable_micro_bundles: false,
                small_file_threshold_bytes: 2 * 1024 * 1024,
                target_bundle_bytes: 16 * 1024 * 1024,
                max_concurrent_uploads: 2,
                chunk_concurrency_per_file: 8,
                files: vec![UploadFileSpec {
                    local_path: src_file,
                    rel_path: "dynamic-5mb.bin".into(),
                    target_folder: Some("volume3/FogMaly/bench".into()),
                    target_volume: Some("volume3".into()),
                    target_account: Some("FogMaly".into()),
                }],
            },
            task_store,
        )
        .await
        .unwrap();

        assert_eq!(snaps.len(), 1);
        assert_eq!(snaps[0].status, "completed", "{:?}", snaps[0].error);
        tokio::time::timeout(Duration::from_secs(15), nas_task).await.unwrap().unwrap();

        // 5. Verify exact byte-for-byte landing
        assert_eq!(
            std::fs::read(nas_vol3.join("FogMaly/bench/dynamic-5mb.bin")).unwrap(),
            file_bytes
        );

        // 6. Verify work-stealing routed >= 75% of chunks (>= 15/20) through fs-jp-fast!
        let (fast_count, slow_count) = {
            let map = cp_state.ready_log.lock().unwrap();
            let (entries, done) = map.get("r2_dyn_test_001").unwrap();
            assert!(*done, "uploader_done must be announced");
            let fc = entries.iter().filter(|c| c.provider_id == "fs-jp-fast").count();
            let sc = entries.iter().filter(|c| c.provider_id == "fs-kr-slow").count();
            (fc, sc)
        };
        assert!(
            fast_count >= 15,
            "dynamic work-stealing should route >=75% through fast provider, got fast={fast_count} slow={slow_count}"
        );

        // 7. Verify provider_stats were reported by BOTH uploader and receiver
        assert!(!cp_state.uploader_stats.lock().unwrap().is_empty());
        {
            let comp = cp_state.completed.lock().unwrap();
            assert_eq!(comp.len(), 1);
            assert!(comp[0].1.success);
            assert!(!comp[0].1.provider_stats.is_empty());
        }

        // 8. Verify BOTH providers evicted RAM back to (0, 0)
        tokio::time::sleep(Duration::from_millis(180)).await;
        for (idx, st) in prov_states.iter().enumerate() {
            assert_eq!(
                st.relay.stats(),
                (0, 0),
                "dynamic provider {idx} RAM must be evicted to 0 bytes"
            );
        }
    }

    #[tokio::test]
    async fn sidecar_sse_live_events_and_cancel_endpoint() {
        use futures_util::StreamExt;
        let state = Arc::new(SidecarState::new("sse-tok".into()));
        let cancel_tok = CancellationToken::new();
        state
            .cancel_tokens
            .lock()
            .unwrap()
            .insert("task_abort_me".into(), cancel_tok.clone());

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(listener, build_sidecar_router(state)).await.unwrap();
        });

        let client = reqwest::Client::new();
        let sse_resp = client
            .get(format!("http://{addr}/api/v1/events"))
            .header("x-sidecar-token", "sse-tok")
            .send()
            .await
            .unwrap();
        assert_eq!(sse_resp.status(), StatusCode::OK);
        let mut stream = sse_resp.bytes_stream();

        // First chunk is the initial snapshot SSE frame
        let first = tokio::time::timeout(Duration::from_secs(3), stream.next())
            .await
            .unwrap()
            .unwrap()
            .unwrap();
        let first_text = String::from_utf8_lossy(&first);
        assert!(first_text.contains("event: snapshot"));

        // Cancel active task -> triggers CancellationToken & broadcasts SSE event!
        let cancel_resp = client
            .post(format!("http://{addr}/api/v1/uploads/cancel/task_abort_me"))
            .header("x-sidecar-token", "sse-tok")
            .send()
            .await
            .unwrap();
        assert_eq!(cancel_resp.status(), StatusCode::OK);
        let cbody: serde_json::Value = cancel_resp.json().await.unwrap();
        assert_eq!(cbody["ok"], true);
        assert!(cancel_tok.is_cancelled());

        let next = tokio::time::timeout(Duration::from_secs(3), stream.next())
            .await
            .unwrap()
            .unwrap()
            .unwrap();
        let next_text = String::from_utf8_lossy(&next);
        assert!(next_text.contains("event: task_cancelled"));
        assert!(next_text.contains("task_abort_me"));
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 4)]
    async fn desktop_daemon_rust_runtime_onboard_vault_browse_and_download() {
        use crate::daemon_http::build_desktop_daemon_router;
        use crate::runtime::DesktopRuntime;
        use crate::store::DesktopStore;
        use axum::extract::Query;
        use fognas_consumer::control::ControlClient;
        use fognas_consumer::relay_v2_send::serve_relay_v2_fetch;
        use fognas_proto::auth::{issue_upload_token, UploadTokenParams};
        use fognas_proto::hash::DualHasher;
        use fognas_proto::schema::{
            RelayV2ChunkRoute, RelayV2CompleteRequest, RelayV2ConsumerProvider, RelayV2FetchJob,
            RelayV2FetchStatus, RelayV2InitResponse, RelayV2PendingSession, RelayV2UploaderProvider,
        };
        use fognas_provider::catalog::FileCatalog;
        use fognas_provider::relay::CutThroughRelayStore;
        use fognas_provider::server::{build_router_with_v1, ProviderState};
        use std::time::{SystemTime, UNIX_EPOCH};
        use tokio::sync::Semaphore;

        let tmp = tempfile::tempdir().unwrap();
        let nas_root = tmp.path().join("nas_vol");
        std::fs::create_dir_all(nas_root.join("FogMaly")).unwrap();
        let payload = vec![0x3Cu8; 384 * 1024];
        let digest = DualHasher::hash_bytes(&payload);
        let nas_file = nas_root.join("FogMaly/video-sample.mp4");
        std::fs::write(&nas_file, &payload).unwrap();

        // Spawn a Phase 3 v1-disabled relay-v2 provider
        const PROV_SECRET: &str = "prov-dl-secret";
        let prov_dir = tmp.path().join("prov");
        std::fs::create_dir_all(&prov_dir).unwrap();
        let prov_state = Arc::new(ProviderState {
            catalog: Arc::new(FileCatalog::new(prov_dir.clone()).unwrap()),
            relay: Arc::new(CutThroughRelayStore::new(prov_dir.join(".relay"), 8 * 1024 * 1024)),
            node_id: Some("fs-jp-dl-1".into()),
            node_token: Some(PROV_SECRET.into()),
            static_token: None,
            allow_unauthenticated: false,
            health_instance: None,
            peer_http: reqwest::Client::new(),
            concurrency_limit: Arc::new(Semaphore::new(16)),
            inventory_notify: None,
        });
        let p_listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let p_addr = p_listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(p_listener, build_router_with_v1(prov_state, false))
                .await
                .unwrap();
        });

        #[derive(Default)]
        struct DaemonMockCp {
            prov_base: String,
            nas_file_path: String,
            file_size: u64,
            v1_hits: Mutex<u32>,
            jobs: Mutex<Vec<RelayV2FetchJob>>,
            fetches: Mutex<HashMap<String, RelayV2FetchStatus>>,
            pending: Mutex<Vec<RelayV2PendingSession>>,
        }
        let cp = Arc::new(DaemonMockCp {
            prov_base: format!("http://{p_addr}"),
            nas_file_path: nas_file.to_string_lossy().to_string(),
            file_size: payload.len() as u64,
            ..DaemonMockCp::default()
        });

        let cp_router = Router::new()
            .route("/api/nodes/self", get(|| async { Json(serde_json::json!({ "node_id": "fs-win-rust-desktop" })) }))
            .route("/api/nodes/heartbeat", post(|| async { Json(serde_json::json!({ "ok": true })) }))
            .route("/api/nodes/self/data-plane-status", put(|| async { Json(serde_json::json!({ "ok": true })) }))
            .route("/api/desktop/devices", get(|| async {
                Json(serde_json::json!([{
                    "node_id": "fs-cn-synology-sa6400",
                    "name": "群晖 NAS",
                    "kind": "nas",
                    "online": true,
                    "is_current_device": false,
                    "is_default_target": true,
                    "storage_free_gb": 12000.5,
                    "storage_total_gb": 24000.0,
                    "last_seen_at": "2026-12-03T00:00:00Z"
                }]))
            }))
            .route("/api/desktop/files", get({
                let hash = digest.sha256_prefixed.clone();
                let sz = payload.len() as u64;
                move || {
                    let hash = hash.clone();
                    async move {
                        Json(serde_json::json!([{
                            "content_hash": hash,
                            "file_name": "video-sample.mp4",
                            "size_bytes": sz,
                            "updated_at": "2026-12-03T00:00:00Z",
                            "stored_on_label": "群晖 NAS",
                            "category": "video",
                            "available": true,
                            "landed": true,
                        }]))
                    }
                }
            }))
            .route("/api/desktop/traffic", get(|| async { Json(serde_json::json!({ "days": 7, "daily": [] })) }))
            .route("/api/desktop/storage/browse", get(|| async {
                Json(serde_json::json!({
                    "path": "",
                    "parent": null,
                    "entries": [{ "name": "volume3", "path": "volume3", "kind": "volume" }]
                }))
            }))
            .route("/api/desktop/dispatch", post(|State(st): State<Arc<DaemonMockCp>>| async move {
                *st.v1_hits.lock().unwrap() += 1;
                StatusCode::GONE
            }))
            .route("/api/transfers/plans", get(|State(st): State<Arc<DaemonMockCp>>| async move {
                *st.v1_hits.lock().unwrap() += 1;
                StatusCode::GONE
            }))
            .route("/api/desktop/relay-v2/pending", get(|State(st): State<Arc<DaemonMockCp>>, Query(q): Query<HashMap<String, String>>| async move {
                if q.get("limit").map(String::as_str) == Some("0") {
                    return Json(Vec::<RelayV2PendingSession>::new());
                }
                Json(std::mem::take(&mut *st.pending.lock().unwrap()))
            }))
            .route("/api/desktop/relay-v2/fetch", post(|State(st): State<Arc<DaemonMockCp>>, Json(body): Json<serde_json::Value>| async move {
                let hash = body["content_hash"].as_str().unwrap().to_string();
                let fid = "f2_daemon_1".to_string();
                let status = RelayV2FetchStatus {
                    fetch_id: fid.clone(),
                    status: "queued".into(),
                    content_hash: hash.clone(),
                    size_bytes: st.file_size,
                    file_name: "video-sample.mp4".into(),
                    source_node_id: "fs-cn-synology-sa6400".into(),
                    transfer_id: None,
                    bytes_transferred: 0,
                    error: None,
                };
                st.fetches.lock().unwrap().insert(fid.clone(), status.clone());
                st.jobs.lock().unwrap().push(RelayV2FetchJob {
                    fetch_id: fid,
                    content_hash: hash,
                    size_bytes: st.file_size,
                    file_name: "video-sample.mp4".into(),
                    source_path: st.nas_file_path.clone(),
                    requester_node_id: "fs-win-rust-desktop".into(),
                });
                (StatusCode::CREATED, Json(status))
            }))
            .route("/api/desktop/relay-v2/fetch-pending", get(|State(st): State<Arc<DaemonMockCp>>| async move {
                Json(std::mem::take(&mut *st.jobs.lock().unwrap()))
            }))
            .route("/api/desktop/relay-v2/fetch/:fid", get(|State(st): State<Arc<DaemonMockCp>>, AxumPath(fid): AxumPath<String>| async move {
                Json(st.fetches.lock().unwrap()[&fid].clone())
            }))
            .route("/api/desktop/relay-v2/fetch/:fid/start", post(|State(st): State<Arc<DaemonMockCp>>, AxumPath(fid): AxumPath<String>, Json(body): Json<serde_json::Value>| async move {
                let f = st.fetches.lock().unwrap()[&fid].clone();
                let tid = format!("r2_{fid}");
                let chunk_size = body["chunk_size"].as_u64().unwrap_or(1024 * 1024);
                let total = f.size_bytes.div_ceil(chunk_size).max(1) as u32;
                let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_secs() as i64;
                let tok = |op: &str| {
                    issue_upload_token(
                        PROV_SECRET.as_bytes(),
                        &UploadTokenParams {
                            provider_id: "fs-jp-dl-1",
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
                let get_tok = tok("relay_get");
                let ack_tok = tok("relay_ack");
                let put_tok = tok("relay_put");
                let tmpl = format!("{}/agent/v2/relay/{tid}/chunks/{{chunk_index}}", st.prov_base);
                let routes: Vec<RelayV2ChunkRoute> = (0..total)
                    .map(|i| {
                        let off = u64::from(i) * chunk_size;
                        RelayV2ChunkRoute {
                            chunk_index: i,
                            offset: off,
                            length: chunk_size.min(f.size_bytes - off),
                            provider_ids: vec!["fs-jp-dl-1".into()],
                            tail_mirrored: false,
                        }
                    })
                    .collect();
                st.pending.lock().unwrap().push(RelayV2PendingSession {
                    transfer_id: tid.clone(),
                    file_name: f.file_name.clone(),
                    size_bytes: f.size_bytes,
                    content_hash: f.content_hash.clone(),
                    blake3_hash: None,
                    chunk_size,
                    total_chunks: total,
                    target_node_id: "fs-win-rust-desktop".into(),
                    target_folder: None,
                    is_micro_bundle: false,
                    dynamic_routing: false,
                    status: "claimed".into(),
                    claimed_by: None,
                    fetch_id: Some(fid.clone()),
                    providers: vec![RelayV2ConsumerProvider {
                        provider_id: "fs-jp-dl-1".into(),
                        get_url_template: tmpl.clone(),
                        delete_url_template: tmpl.clone(),
                        parallelism_cap: 4,
                        relay_get_token: get_tok,
                        relay_ack_token: ack_tok,
                        expires_at: None,
                    }],
                    chunk_routes: routes.clone(),
                });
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
                        target_node_id: "fs-win-rust-desktop".into(),
                        target_folder: None,
                        is_micro_bundle: false,
                        dynamic_routing: false,
                        status: "streaming".into(),
                        tail_mirrored_chunks: 0,
                        relay_chunk_ttl_seconds: Some(600),
                        providers: vec![RelayV2UploaderProvider {
                            provider_id: "fs-jp-dl-1".into(),
                            put_url_template: tmpl,
                            parallelism_cap: 4,
                            relay_put_token: put_tok,
                            expires_at: None,
                        }],
                        chunk_routes: routes,
                    }),
                )
            }))
            .route("/api/desktop/relay-v2/:tid/complete", post(|Json(_body): Json<RelayV2CompleteRequest>| async move {
                Json(serde_json::json!({ "status": "landed" }))
            }))
            .with_state(Arc::clone(&cp));

        let cp_listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let cp_addr = cp_listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(cp_listener, cp_router).await.unwrap();
        });

        // Background NAS sender serving fetch jobs
        let nas_cp_url = format!("http://{cp_addr}");
        let nas_roots = vec![nas_root.clone()];
        tokio::spawn(async move {
            let control = Arc::new(
                ControlClient::new(&nas_cp_url, "nas-tok", None, Duration::from_secs(10)).unwrap(),
            );
            loop {
                if let Ok(jobs) = control.claim_relay_v2_fetches("fs-cn-synology-sa6400", 2).await {
                    for job in jobs {
                        let client = reqwest::Client::new();
                        let _ = serve_relay_v2_fetch(&control, &job, &nas_roots, Arc::new(move |_: &str| client.clone()), 2).await;
                    }
                }
                tokio::time::sleep(Duration::from_millis(25)).await;
            }
        });

        let home_dir = tmp.path().join("fognas_home");
        let out_dir = tmp.path().join("downloads");
        let store = DesktopStore::new(home_dir).unwrap();
        let d_listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let d_addr = d_listener.local_addr().unwrap();
        let runtime = DesktopRuntime::new(store, d_addr.port());
        let daemon_tok = "daemon-bearer-secret".to_string();
        tokio::spawn(async move {
            axum::serve(
                d_listener,
                build_desktop_daemon_router(runtime, daemon_tok),
            )
            .await
            .unwrap();
        });

        let client = reqwest::Client::new();
        // 1. Onboard bundle
        let ob = client
            .post(format!("http://{d_addr}/api/onboard/bundle"))
            .bearer_auth("daemon-bearer-secret")
            .json(&serde_json::json!({
                "controlUrl": format!("http://{cp_addr}"),
                "nodeId": "fs-win-rust-desktop",
                "nodeToken": "desktop-tok-123",
                "outputDir": out_dir.to_string_lossy(),
            }))
            .send()
            .await
            .unwrap();
        assert_eq!(ob.status(), StatusCode::OK);
        let ob_json: serde_json::Value = ob.json().await.unwrap();
        assert_eq!(ob_json["state"]["health"]["configured"], true);
        assert_eq!(ob_json["state"]["devices"][0]["nodeId"], "fs-cn-synology-sa6400");

        // 2. Browse NAS tree via Rust daemon
        let br = client
            .post(format!("http://{d_addr}/api/nas/browse"))
            .bearer_auth("daemon-bearer-secret")
            .json(&serde_json::json!({ "path": "" }))
            .send()
            .await
            .unwrap();
        assert_eq!(br.status(), StatusCode::OK);
        let br_json: serde_json::Value = br.json().await.unwrap();
        assert_eq!(br_json["entries"][0]["name"], "volume3");

        // 3. Vault passcode setup + verify + wrong password rejected
        let vs = client
            .post(format!("http://{d_addr}/api/drive/vault/setup"))
            .bearer_auth("daemon-bearer-secret")
            .json(&serde_json::json!({ "passcode": "9527" }))
            .send()
            .await
            .unwrap();
        assert_eq!(vs.status(), StatusCode::OK);
        let vv_ok = client
            .post(format!("http://{d_addr}/api/drive/vault/verify"))
            .bearer_auth("daemon-bearer-secret")
            .json(&serde_json::json!({ "passcode": "9527" }))
            .send()
            .await
            .unwrap();
        assert_eq!(vv_ok.status(), StatusCode::OK);
        let vv_bad = client
            .post(format!("http://{d_addr}/api/drive/vault/verify"))
            .bearer_auth("daemon-bearer-secret")
            .json(&serde_json::json!({ "passcode": "0000" }))
            .send()
            .await
            .unwrap();
        assert_eq!(vv_bad.status(), StatusCode::FORBIDDEN);

        // 4a. Phase 3: /api/poll must never hit retired v1 /api/transfers/plans, and remote v1 dispatch is rejected
        let poll = client
            .post(format!("http://{d_addr}/api/poll"))
            .bearer_auth("daemon-bearer-secret")
            .send()
            .await
            .unwrap();
        assert_eq!(poll.status(), StatusCode::OK);
        assert_eq!(poll.json::<serde_json::Value>().await.unwrap()["queued"], 0);

        let remote_push = client
            .post(format!("http://{d_addr}/api/workspace/dispatch"))
            .bearer_auth("daemon-bearer-secret")
            .json(&serde_json::json!({
                "contentHash": digest.sha256_prefixed,
                "targetNodeId": "fs-cn-synology-sa6400",
            }))
            .send()
            .await
            .unwrap();
        assert_eq!(remote_push.status(), StatusCode::BAD_REQUEST);

        // 4b. Phase 2+3: Download to this PC via /api/workspace/dispatch -> relay-v2 fetch through v1-disabled provider!
        let dl = client
            .post(format!("http://{d_addr}/api/workspace/dispatch"))
            .bearer_auth("daemon-bearer-secret")
            .json(&serde_json::json!({
                "contentHash": digest.sha256_prefixed,
                "targetNodeId": "fs-win-rust-desktop",
            }))
            .send()
            .await
            .unwrap();
        assert_eq!(dl.status(), StatusCode::CREATED);
        assert_eq!(dl.json::<serde_json::Value>().await.unwrap()["status"], "fetching");

        // Wait for history to record the completed fetch
        let mut saved_path = String::new();
        for _ in 0..80 {
            let state_resp: serde_json::Value = client
                .get(format!("http://{d_addr}/api/state"))
                .bearer_auth("daemon-bearer-secret")
                .send()
                .await
                .unwrap()
                .json()
                .await
                .unwrap();
            if let Some(arr) = state_resp["history"].as_array() {
                if !arr.is_empty() {
                    assert_eq!(arr[0]["status"], "completed", "{arr:?}");
                    saved_path = arr[0]["savedPath"].as_str().unwrap_or("").to_string();
                    break;
                }
            }
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
        assert!(!saved_path.is_empty(), "relay-v2 fetch did not land in time");
        assert_eq!(std::fs::read(&saved_path).unwrap(), payload);
        assert_eq!(*cp.v1_hits.lock().unwrap(), 0, "retired v1 endpoints must never be called");

        // 5. Verify Range media preview token streaming works for downloaded MP4!
        let pinfo: serde_json::Value = client
            .post(format!("http://{d_addr}/api/files/preview-info"))
            .bearer_auth("daemon-bearer-secret")
            .json(&serde_json::json!({ "contentHash": digest.sha256_prefixed }))
            .send()
            .await
            .unwrap()
            .json()
            .await
            .unwrap();
        assert_eq!(pinfo["available"], true);
        assert_eq!(pinfo["kind"], "video");
        let mtok = pinfo["mediaToken"].as_str().unwrap();
        let range_resp = client
            .get(format!("http://{d_addr}/api/files/media?token={mtok}"))
            .header("Range", "bytes=0-1023")
            .send()
            .await
            .unwrap();
        assert_eq!(range_resp.status(), StatusCode::PARTIAL_CONTENT);
        assert_eq!(range_resp.bytes().await.unwrap().len(), 1024);
    }
}
