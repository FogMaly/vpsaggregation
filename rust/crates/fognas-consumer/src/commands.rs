//! Platform <-> NAS client mutual-control command poller & executor (D8).
//!
//! Long-polls `GET /api/clients/self/commands/next?wait_seconds=25`, executes
//! allowlisted v1 commands (`status`, `pause_receive`, `resume_receive`,
//! `set_limits`, `send`), persists runtime limits atomically, and reports
//! structured JSON results back to `POST /api/clients/self/commands/{id}/result`.

use std::collections::HashSet;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use fognas_proto::schema::{
    ClientCommandItem, ClientCommandResultRequest, ClientTransferCreateRequest,
};
use fognas_storage::volume::query_volume_usage;
use serde::{Deserialize, Serialize};
use tokio::sync::Notify;
use tokio_util::sync::CancellationToken;

use crate::control::ControlClient;
use crate::relay_v2::RelayV2RecvPool;
use crate::relay_v2_send::RelayV2SendPool;

pub const MAX_SESSIONS_MIN: usize = 1;
pub const MAX_SESSIONS_MAX: usize = 32;
pub const LANE_CAP_MIN: usize = 1;
pub const LANE_CAP_MAX: usize = 16;
pub const LIMITS_FILENAME: &str = "consumer-limits.json";

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct PersistedLimits {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub max_sessions: Option<usize>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub lane_cap: Option<usize>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub paused_receive: Option<bool>,
}

pub fn load_persisted_limits(path: &Path) -> Option<PersistedLimits> {
    let raw = std::fs::read(path).ok()?;
    let mut parsed: PersistedLimits = serde_json::from_slice(&raw).ok()?;
    if let Some(ms) = parsed.max_sessions {
        if !(MAX_SESSIONS_MIN..=MAX_SESSIONS_MAX).contains(&ms) {
            parsed.max_sessions = None;
        }
    }
    if let Some(lc) = parsed.lane_cap {
        if !(LANE_CAP_MIN..=LANE_CAP_MAX).contains(&lc) {
            parsed.lane_cap = None;
        }
    }
    Some(parsed)
}

pub fn save_persisted_limits(path: &Path, limits: &PersistedLimits) -> anyhow::Result<()> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let tmp = path.with_extension(format!("json.tmp.{}", std::process::id()));
    let bytes = serde_json::to_vec_pretty(limits)?;
    std::fs::write(&tmp, bytes)?;
    std::fs::rename(&tmp, path)?;
    Ok(())
}

/// Runtime control state shared between the relay-v2 poll loops and the D8 command executor.
pub struct ConsumerControlState {
    pub node_id: String,
    pub worker_id: String,
    pub version: String,
    pub release_sha256: String,
    paused_receive: AtomicBool,
    /// `0` means unlimited receive sessions; `1..=32` enforces a dynamic session cap.
    max_sessions: AtomicUsize,
    lane_cap: AtomicUsize,
    active_recv_sessions: Mutex<HashSet<String>>,
    active_send_sessions: Mutex<HashSet<String>>,
    pub recv_pool: Arc<RelayV2RecvPool>,
    pub send_pool: Arc<RelayV2SendPool>,
    disk_roots: Vec<(String, PathBuf)>,
    limits_path: Option<PathBuf>,
    pub poll_wakeup: Arc<Notify>,
}

impl ConsumerControlState {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        node_id: String,
        worker_id: String,
        release_sha256: String,
        initial_max_sessions: usize,
        initial_lane_cap: usize,
        recv_pool: Arc<RelayV2RecvPool>,
        send_pool: Arc<RelayV2SendPool>,
        disk_roots: Vec<(String, PathBuf)>,
        limits_path: Option<PathBuf>,
    ) -> Arc<Self> {
        let mut max_sessions = initial_max_sessions;
        let mut lane_cap = initial_lane_cap.max(1);
        let mut paused_receive = false;

        if let Some(ref p) = limits_path {
            if let Some(saved) = load_persisted_limits(p) {
                if let Some(ms) = saved.max_sessions {
                    max_sessions = ms;
                }
                if let Some(lc) = saved.lane_cap {
                    lane_cap = lc;
                    recv_pool.set_cap(lc);
                    send_pool.set_cap(lc);
                }
                if let Some(paused) = saved.paused_receive {
                    paused_receive = paused;
                }
                tracing::info!(
                    path = %p.display(),
                    max_sessions,
                    lane_cap,
                    paused_receive,
                    "loaded persisted consumer control state"
                );
            }
        }

        Arc::new(Self {
            node_id,
            worker_id,
            version: env!("CARGO_PKG_VERSION").to_string(),
            release_sha256,
            paused_receive: AtomicBool::new(paused_receive),
            max_sessions: AtomicUsize::new(max_sessions),
            lane_cap: AtomicUsize::new(lane_cap),
            active_recv_sessions: Mutex::new(HashSet::new()),
            active_send_sessions: Mutex::new(HashSet::new()),
            recv_pool,
            send_pool,
            disk_roots,
            limits_path,
            poll_wakeup: Arc::new(Notify::new()),
        })
    }

    pub fn is_receive_paused(&self) -> bool {
        self.paused_receive.load(Ordering::Acquire)
    }

    pub fn max_sessions(&self) -> usize {
        self.max_sessions.load(Ordering::Acquire)
    }

    pub fn lane_cap(&self) -> usize {
        self.lane_cap.load(Ordering::Acquire)
    }

    pub fn try_register_recv_session(&self, transfer_id: &str) -> bool {
        self.active_recv_sessions
            .lock()
            .unwrap()
            .insert(transfer_id.to_string())
    }

    pub fn unregister_recv_session(&self, transfer_id: &str) {
        self.active_recv_sessions.lock().unwrap().remove(transfer_id);
    }

    pub fn active_recv_count(&self) -> usize {
        self.active_recv_sessions.lock().unwrap().len()
    }

    pub fn register_send_session(&self, job_id: &str) {
        self.active_send_sessions
            .lock()
            .unwrap()
            .insert(job_id.to_string());
    }

    pub fn unregister_send_session(&self, job_id: &str) {
        self.active_send_sessions.lock().unwrap().remove(job_id);
    }

    /// Number of new incoming relay-v2 sessions this consumer is willing to claim right now.
    pub fn available_receive_slots(&self, hard_claim_limit: usize) -> usize {
        if self.is_receive_paused() {
            return 0;
        }
        let max_s = self.max_sessions();
        if max_s == 0 {
            return hard_claim_limit;
        }
        let active = self.active_recv_count();
        max_s.saturating_sub(active).min(hard_claim_limit)
    }

    pub fn status_snapshot(&self) -> serde_json::Value {
        let mut recv_ids: Vec<String> = self
            .active_recv_sessions
            .lock()
            .unwrap()
            .iter()
            .cloned()
            .collect();
        recv_ids.sort();
        let mut send_ids: Vec<String> = self
            .active_send_sessions
            .lock()
            .unwrap()
            .iter()
            .cloned()
            .collect();
        send_ids.sort();

        let disks: Vec<serde_json::Value> = self
            .disk_roots
            .iter()
            .map(|(label, path)| {
                let usage = query_volume_usage(path);
                serde_json::json!({
                    "label": label,
                    "path": path.display().to_string(),
                    "free_bytes": usage.map(|u| u.free_bytes),
                    "total_bytes": usage.map(|u| u.total_bytes),
                    "used_bytes": usage.map(|u| u.used_bytes),
                })
            })
            .collect();

        serde_json::json!({
            "version": self.version,
            "release_sha256": self.release_sha256,
            "node_id": self.node_id,
            "worker_id": self.worker_id,
            "paused_receive": self.is_receive_paused(),
            "max_sessions": self.max_sessions(),
            "lane_cap": self.lane_cap(),
            "active_sessions": recv_ids.len() + send_ids.len(),
            "active_recv_sessions": recv_ids,
            "active_send_sessions": send_ids,
            "recv_lane_cap": self.recv_pool.cap(),
            "recv_lanes_in_use": self.recv_pool.active_total(),
            "recv_lanes_by_provider": self.recv_pool.active_per_provider_snapshot(),
            "send_lane_cap": self.send_pool.cap(),
            "send_lanes_in_use": self.send_pool.active_total(),
            "disks": disks,
        })
    }

    fn persist_state(&self) -> anyhow::Result<Option<String>> {
        let Some(ref p) = self.limits_path else {
            return Ok(None);
        };
        let ms = self.max_sessions();
        let persisted = PersistedLimits {
            max_sessions: (ms > 0).then_some(ms),
            lane_cap: Some(self.lane_cap()),
            paused_receive: Some(self.is_receive_paused()),
        };
        save_persisted_limits(p, &persisted)?;
        Ok(Some(p.display().to_string()))
    }

    pub async fn execute_command(
        &self,
        control: &ControlClient,
        cmd: &ClientCommandItem,
    ) -> ClientCommandResultRequest {
        match cmd.kind.as_str() {
            "status" => ClientCommandResultRequest {
                status: "done".into(),
                result: Some(self.status_snapshot()),
                error: None,
            },
            "pause_receive" => {
                self.paused_receive.store(true, Ordering::Release);
                let persisted_path = match self.persist_state() {
                    Ok(p) => p,
                    Err(err) => {
                        return ClientCommandResultRequest {
                            status: "failed".into(),
                            result: None,
                            error: Some(format!("failed to persist paused_receive state: {err}")),
                        };
                    }
                };
                self.poll_wakeup.notify_one();
                // Push paused=true to CP immediately before acknowledging the command so
                // subsequent transfers targeting this node see 409 target_receive_paused right away.
                let synced = control
                    .claim_pending_relay_v2_with_pause(&self.node_id, &self.worker_id, 0, Some(true))
                    .await
                    .is_ok();
                ClientCommandResultRequest {
                    status: "done".into(),
                    result: Some(serde_json::json!({
                        "paused_receive": true,
                        "control_plane_synced": synced,
                        "active_recv_sessions": self.active_recv_count(),
                        "persisted_path": persisted_path,
                    })),
                    error: None,
                }
            }
            "resume_receive" => {
                self.paused_receive.store(false, Ordering::Release);
                let persisted_path = match self.persist_state() {
                    Ok(p) => p,
                    Err(err) => {
                        return ClientCommandResultRequest {
                            status: "failed".into(),
                            result: None,
                            error: Some(format!("failed to persist paused_receive state: {err}")),
                        };
                    }
                };
                let synced = control
                    .claim_pending_relay_v2_with_pause(&self.node_id, &self.worker_id, 0, Some(false))
                    .await
                    .is_ok();
                self.poll_wakeup.notify_one();
                ClientCommandResultRequest {
                    status: "done".into(),
                    result: Some(serde_json::json!({
                        "paused_receive": false,
                        "control_plane_synced": synced,
                        "persisted_path": persisted_path,
                    })),
                    error: None,
                }
            }
            "set_limits" => self.handle_set_limits(&cmd.args),
            "send" => self.handle_send(control, &cmd.args).await,
            other => ClientCommandResultRequest {
                status: "failed".into(),
                result: None,
                error: Some(format!("unsupported_command_kind: {other}")),
            },
        }
    }

    fn handle_set_limits(&self, args: &serde_json::Value) -> ClientCommandResultRequest {
        let Some(obj) = args.as_object() else {
            return ClientCommandResultRequest {
                status: "failed".into(),
                result: None,
                error: Some("set_limits args must be an object".into()),
            };
        };

        let mut next_max_sessions: Option<usize> = None;
        let mut next_lane_cap: Option<usize> = None;

        if let Some(val) = obj.get("max_sessions") {
            if !val.is_null() {
                let Some(n) = val.as_u64() else {
                    return ClientCommandResultRequest {
                        status: "failed".into(),
                        result: None,
                        error: Some("max_sessions must be an integer between 1 and 32".into()),
                    };
                };
                let n = n as usize;
                if !(MAX_SESSIONS_MIN..=MAX_SESSIONS_MAX).contains(&n) {
                    return ClientCommandResultRequest {
                        status: "failed".into(),
                        result: None,
                        error: Some(format!(
                            "max_sessions out of range ({MAX_SESSIONS_MIN}..={MAX_SESSIONS_MAX})"
                        )),
                    };
                }
                next_max_sessions = Some(n);
            }
        }

        if let Some(val) = obj.get("lane_cap") {
            if !val.is_null() {
                let Some(n) = val.as_u64() else {
                    return ClientCommandResultRequest {
                        status: "failed".into(),
                        result: None,
                        error: Some("lane_cap must be an integer between 1 and 16".into()),
                    };
                };
                let n = n as usize;
                if !(LANE_CAP_MIN..=LANE_CAP_MAX).contains(&n) {
                    return ClientCommandResultRequest {
                        status: "failed".into(),
                        result: None,
                        error: Some(format!(
                            "lane_cap out of range ({LANE_CAP_MIN}..={LANE_CAP_MAX})"
                        )),
                    };
                }
                next_lane_cap = Some(n);
            }
        }

        if next_max_sessions.is_none() && next_lane_cap.is_none() {
            return ClientCommandResultRequest {
                status: "failed".into(),
                result: None,
                error: Some("set_limits requires max_sessions and/or lane_cap".into()),
            };
        }

        if let Some(ms) = next_max_sessions {
            self.max_sessions.store(ms, Ordering::Release);
        }
        if let Some(lc) = next_lane_cap {
            self.lane_cap.store(lc, Ordering::Release);
            self.recv_pool.set_cap(lc);
            self.send_pool.set_cap(lc);
        }
        self.poll_wakeup.notify_one();

        let effective_max_sessions = self.max_sessions();
        let effective_lane_cap = self.lane_cap();
        let persisted_path = match self.persist_state() {
            Ok(p) => p,
            Err(err) => {
                return ClientCommandResultRequest {
                    status: "failed".into(),
                    result: None,
                    error: Some(format!("failed to persist consumer limits: {err}")),
                };
            }
        };

        tracing::info!(
            max_sessions = effective_max_sessions,
            lane_cap = effective_lane_cap,
            persisted_path = ?persisted_path,
            "applied set_limits command"
        );

        ClientCommandResultRequest {
            status: "done".into(),
            result: Some(serde_json::json!({
                "max_sessions": effective_max_sessions,
                "lane_cap": effective_lane_cap,
                "recv_lane_cap": self.recv_pool.cap(),
                "send_lane_cap": self.send_pool.cap(),
                "persisted_path": persisted_path,
            })),
            error: None,
        }
    }

    async fn handle_send(
        &self,
        control: &ControlClient,
        args: &serde_json::Value,
    ) -> ClientCommandResultRequest {
        let target_node_id = args
            .get("target_node_id")
            .and_then(|v| v.as_str())
            .map(str::trim)
            .unwrap_or("");
        let path = args
            .get("path")
            .and_then(|v| v.as_str())
            .map(str::trim)
            .unwrap_or("");
        let target_folder = args
            .get("target_folder")
            .and_then(|v| v.as_str())
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);

        if target_node_id.is_empty() || path.is_empty() {
            return ClientCommandResultRequest {
                status: "failed".into(),
                result: None,
                error: Some("send requires non-empty target_node_id and path".into()),
            };
        }

        let req = ClientTransferCreateRequest {
            source_node_id: Some(self.node_id.clone()),
            target_node_id: target_node_id.to_string(),
            source_path: path.to_string(),
            file_name: None,
            size_bytes: None,
            content_hash: None,
            target_folder,
        };
        match control.create_self_transfer(&req).await {
            Ok(status) => {
                let job_id = status
                    .transfer_job_id
                    .clone()
                    .unwrap_or_else(|| status.fetch_id.clone());
                ClientCommandResultRequest {
                    status: "done".into(),
                    result: Some(serde_json::json!({
                        "transfer_job_id": job_id,
                        "fetch_id": status.fetch_id,
                        "status": status.status,
                        "source_node_id": status.source_node_id,
                        "target_node_id": status.target_node_id.unwrap_or_else(|| target_node_id.to_string()),
                        "file_name": status.file_name,
                    })),
                    error: None,
                }
            }
            Err(err) => ClientCommandResultRequest {
                status: "failed".into(),
                result: None,
                error: Some(err.to_string()),
            },
        }
    }
}

/// Long-polling command worker spawned by `fognas-consumer`.
pub async fn run_command_poller(
    control: Arc<ControlClient>,
    state: Arc<ConsumerControlState>,
    cancel: CancellationToken,
) {
    loop {
        if cancel.is_cancelled() {
            break;
        }
        let poll_res = tokio::select! {
            _ = cancel.cancelled() => break,
            res = control.poll_next_client_command(25) => res,
        };
        match poll_res {
            Ok(Some(cmd)) => {
                tracing::info!(command_id = %cmd.id, kind = %cmd.kind, "executing platform client command");
                let result = state.execute_command(&control, &cmd).await;
                if let Err(err) = control.submit_client_command_result(&cmd.id, &result).await {
                    tracing::warn!(
                        command_id = %cmd.id,
                        kind = %cmd.kind,
                        error = %err,
                        "failed to report client command result"
                    );
                }
            }
            Ok(None) => {
                // 204 idle or endpoint unavailable; brief yield before next 25s long-poll
                tokio::select! {
                    _ = cancel.cancelled() => break,
                    _ = tokio::time::sleep(Duration::from_millis(200)) => {}
                }
            }
            Err(err) => {
                tracing::debug!(error = %err, "client command long-poll error");
                tokio::select! {
                    _ = cancel.cancelled() => break,
                    _ = tokio::time::sleep(Duration::from_secs(2)) => {}
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::extract::{Path as AxumPath, Query};
    use axum::http::StatusCode;
    use axum::routing::{get, post};
    use axum::{Json, Router};
    use std::collections::{HashMap, VecDeque};

    #[tokio::test]
    async fn commands_status_pause_resume_set_limits_and_send_work_end_to_end() {
        let tmp = tempfile::tempdir().unwrap();
        let limits_file = tmp.path().join(LIMITS_FILENAME);

        let paused_seen: Arc<Mutex<Vec<String>>> = Arc::default();
        let paused_seen_srv = Arc::clone(&paused_seen);
        let transfer_created: Arc<Mutex<Vec<serde_json::Value>>> = Arc::default();
        let transfer_created_srv = Arc::clone(&transfer_created);

        let queue: Arc<Mutex<VecDeque<ClientCommandItem>>> = Arc::new(Mutex::new(VecDeque::from([
            ClientCommandItem {
                id: "cmd-1".into(),
                node_id: "nas-a".into(),
                kind: "status".into(),
                args: serde_json::json!({}),
                status: "claimed".into(),
                created_by: "admin".into(),
                created_at: None,
                claimed_at: None,
                finished_at: None,
                result: None,
            },
            ClientCommandItem {
                id: "cmd-2".into(),
                node_id: "nas-a".into(),
                kind: "pause_receive".into(),
                args: serde_json::json!({}),
                status: "claimed".into(),
                created_by: "admin".into(),
                created_at: None,
                claimed_at: None,
                finished_at: None,
                result: None,
            },
            ClientCommandItem {
                id: "cmd-3".into(),
                node_id: "nas-a".into(),
                kind: "set_limits".into(),
                args: serde_json::json!({"max_sessions": 3, "lane_cap": 6}),
                status: "claimed".into(),
                created_by: "admin".into(),
                created_at: None,
                claimed_at: None,
                finished_at: None,
                result: None,
            },
            ClientCommandItem {
                id: "cmd-4".into(),
                node_id: "nas-a".into(),
                kind: "send".into(),
                args: serde_json::json!({"target_node_id": "nas-b", "path": "/vol/test.bin"}),
                status: "claimed".into(),
                created_by: "admin".into(),
                created_at: None,
                claimed_at: None,
                finished_at: None,
                result: None,
            },
            ClientCommandItem {
                id: "cmd-5".into(),
                node_id: "nas-a".into(),
                kind: "resume_receive".into(),
                args: serde_json::json!({}),
                status: "claimed".into(),
                created_by: "admin".into(),
                created_at: None,
                claimed_at: None,
                finished_at: None,
                result: None,
            },
        ])));
        let queue_srv = Arc::clone(&queue);
        let results: Arc<Mutex<HashMap<String, serde_json::Value>>> = Arc::default();
        let results_srv = Arc::clone(&results);

        let app = Router::new()
            .route(
                "/api/relay-v2/pending",
                get(move |Query(q): Query<HashMap<String, String>>| {
                    let seen = Arc::clone(&paused_seen_srv);
                    async move {
                        if let Some(p) = q.get("paused") {
                            seen.lock().unwrap().push(p.clone());
                        }
                        Json(serde_json::json!([]))
                    }
                }),
            )
            .route(
                "/api/clients/self/commands/next",
                get(move || {
                    let q = Arc::clone(&queue_srv);
                    async move {
                        match q.lock().unwrap().pop_front() {
                            Some(item) => (StatusCode::OK, Json(serde_json::to_value(item).unwrap())),
                            None => (StatusCode::NO_CONTENT, Json(serde_json::Value::Null)),
                        }
                    }
                }),
            )
            .route(
                "/api/clients/self/commands/:id/result",
                post(move |AxumPath(id): AxumPath<String>, Json(body): Json<serde_json::Value>| {
                    let r = Arc::clone(&results_srv);
                    async move {
                        r.lock().unwrap().insert(id.clone(), body.clone());
                        Json(serde_json::json!({
                            "id": id,
                            "node_id": "nas-a",
                            "kind": "status",
                            "args": {},
                            "status": body.get("status").and_then(|v| v.as_str()).unwrap_or("done"),
                            "created_by": "admin",
                            "result": body.get("result").cloned().unwrap_or(serde_json::Value::Null),
                        }))
                    }
                }),
            )
            .route(
                "/api/clients/self/transfers",
                post(move |Json(body): Json<serde_json::Value>| {
                    let tc = Arc::clone(&transfer_created_srv);
                    async move {
                        tc.lock().unwrap().push(body);
                        (
                            StatusCode::CREATED,
                            Json(serde_json::json!({
                                "fetch_id": "r2f_test1",
                                "transfer_job_id": "r2f_test1",
                                "status": "queued",
                                "content_hash": "",
                                "size_bytes": 0,
                                "file_name": "test.bin",
                                "source_node_id": "nas-a",
                                "target_node_id": "nas-b"
                            })),
                        )
                    }
                }),
            );

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(listener, app).await.unwrap();
        });

        let control = Arc::new(
            ControlClient::new(&format!("http://{addr}"), "tok", None, Duration::from_secs(5)).unwrap(),
        );
        let recv_pool = RelayV2RecvPool::new(12);
        let send_pool = RelayV2SendPool::new(12);
        let state = ConsumerControlState::new(
            "nas-a".into(),
            "nas-a:worker".into(),
            "a".repeat(64),
            0,
            12,
            Arc::clone(&recv_pool),
            Arc::clone(&send_pool),
            vec![("output".into(), tmp.path().to_path_buf())],
            Some(limits_file.clone()),
        );

        let cancel = CancellationToken::new();
        let poller = tokio::spawn(run_command_poller(
            Arc::clone(&control),
            Arc::clone(&state),
            cancel.clone(),
        ));

        for _ in 0..50 {
            if results.lock().unwrap().len() >= 5 {
                break;
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        cancel.cancel();
        let _ = poller.await;

        let res_map = results.lock().unwrap().clone();
        assert_eq!(res_map.len(), 5);
        assert_eq!(res_map["cmd-1"]["status"], "done");
        assert!(res_map["cmd-1"]["result"]["disks"].as_array().unwrap().len() == 1);
        assert_eq!(res_map["cmd-2"]["result"]["paused_receive"], true);
        assert_eq!(res_map["cmd-3"]["result"]["max_sessions"], 3);
        assert_eq!(res_map["cmd-3"]["result"]["lane_cap"], 6);
        assert_eq!(res_map["cmd-4"]["result"]["transfer_job_id"], "r2f_test1");
        assert_eq!(res_map["cmd-5"]["result"]["paused_receive"], false);

        assert!(!state.is_receive_paused());
        assert_eq!(state.max_sessions(), 3);
        assert_eq!(state.lane_cap(), 6);
        assert_eq!(recv_pool.cap(), 6);
        assert_eq!(send_pool.cap(), 6);
        assert_eq!(paused_seen.lock().unwrap().as_slice(), &["true", "false"]);
        assert_eq!(transfer_created.lock().unwrap().len(), 1);

        // Reload persisted limits into a fresh state (survives restart!)
        let recv_pool2 = RelayV2RecvPool::new(16);
        let send_pool2 = RelayV2SendPool::new(16);
        let reloaded = ConsumerControlState::new(
            "nas-a".into(),
            "nas-a:worker".into(),
            "a".repeat(64),
            0,
            16,
            Arc::clone(&recv_pool2),
            Arc::clone(&send_pool2),
            vec![],
            Some(limits_file),
        );
        assert_eq!(reloaded.max_sessions(), 3);
        assert_eq!(reloaded.lane_cap(), 6);
        assert!(!reloaded.is_receive_paused());
        assert_eq!(recv_pool2.cap(), 6);
        assert_eq!(send_pool2.cap(), 6);

        // Pause persists across restart
        let pause_cmd = ClientCommandItem {
            id: "cmd-pause-persist".into(),
            node_id: "nas-a".into(),
            kind: "pause_receive".into(),
            args: serde_json::json!({}),
            status: "claimed".into(),
            created_by: "admin".into(),
            created_at: None,
            claimed_at: None,
            finished_at: None,
            result: None,
        };
        let pause_res = reloaded.execute_command(&control, &pause_cmd).await;
        assert_eq!(pause_res.status, "done");
        assert!(reloaded.is_receive_paused());

        let reloaded_paused = ConsumerControlState::new(
            "nas-a".into(),
            "nas-a:worker".into(),
            "a".repeat(64),
            0,
            16,
            RelayV2RecvPool::new(16),
            RelayV2SendPool::new(16),
            vec![],
            reloaded.limits_path.clone(),
        );
        assert!(
            reloaded_paused.is_receive_paused(),
            "paused_receive must survive consumer restarts"
        );

        // Reject out-of-range limits
        let bad = reloaded.handle_set_limits(&serde_json::json!({"max_sessions": 99}));
        assert_eq!(bad.status, "failed");
    }
}
