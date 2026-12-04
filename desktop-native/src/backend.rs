//! Isolated multi-threaded Tokio backend service hosting `fognas-sidecar`'s `DesktopRuntime`,
//! the loopback Axum HTTP daemon (`daemon-endpoint.json`), background heartbeat/poll loops,
//! and EventBus state projection.
//!
//! Structural invariant: the Slint UI thread NEVER creates or enters a Tokio runtime and NEVER
//! calls `tokio::spawn`. Communication uses strictly typed bidirectional message channels:
//!   - UI -> Backend: `BackendCommand` via `mpsc::UnboundedSender`
//!   - Backend -> UI: `BackendEvent` via `Arc<Mutex<VecDeque<BackendEvent>>>` + wake callback

use crate::media::heic::DecodedImage;
use anyhow::Context;
use fognas_sidecar::daemon_http::build_desktop_daemon_router;
use fognas_sidecar::runtime::DesktopRuntime;
use fognas_sidecar::store::DesktopStore;
use rand::RngCore;
use serde_json::{json, Value};
use std::collections::VecDeque;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::runtime::{Builder, Runtime};
use tokio::sync::mpsc;
use tokio_util::sync::CancellationToken;

pub enum BackendCommand {
    RequestSnapshot,
    SyncWorkspace,
    PollNow,
    SetPaused(bool),
    BrowseNas {
        seq: u64,
        path: String,
    },
    StartUploads {
        file_paths: Vec<String>,
        target_node_id: Option<String>,
        target_volume: Option<String>,
        target_account: Option<String>,
        target_folder: Option<String>,
        dest_label: String,
    },
    DispatchTransfer {
        content_hash: String,
        file_name: String,
    },
    CancelTransfer(String),
    UpdateSettings(Value),
    DecodeLocalImage {
        path: PathBuf,
        max_dim: u32,
    },
}

pub enum BackendEvent {
    StateSnapshot(Value),
    TransferCompleted,
    NasListed {
        seq: u64,
        req_path: String,
        result: Result<Value, String>,
    },
    UploadSubmitted {
        dest_label: String,
        result: Result<Value, String>,
    },
    TransferCancelled {
        #[allow(dead_code)]
        plan_id: String,
        ok: bool,
    },
    SettingsSaved(Result<Value, String>),
    Toast {
        level: &'static str,
        message: String,
    },
    ImageDecoded(Result<DecodedImage, String>),
}

#[derive(Clone)]
pub struct EventInbox {
    queue: Arc<Mutex<VecDeque<BackendEvent>>>,
    wake: Arc<dyn Fn() + Send + Sync + 'static>,
}

impl EventInbox {
    pub fn new(wake: Arc<dyn Fn() + Send + Sync + 'static>) -> Self {
        Self {
            queue: Arc::new(Mutex::new(VecDeque::new())),
            wake,
        }
    }

    pub fn push(&self, ev: BackendEvent) {
        if let Ok(mut q) = self.queue.lock() {
            // Coalesce consecutive StateSnapshot items so rapid progress bursts never pile up.
            if matches!(ev, BackendEvent::StateSnapshot(_))
                && matches!(q.back(), Some(BackendEvent::StateSnapshot(_)))
            {
                q.pop_back();
            }
            q.push_back(ev);
        }
        (self.wake)();
    }

    pub fn drain_all(&self) -> Vec<BackendEvent> {
        self.queue
            .lock()
            .map(|mut q| q.drain(..).collect())
            .unwrap_or_default()
    }
}

pub struct BackendService {
    tx: mpsc::UnboundedSender<BackendCommand>,
    cancel: CancellationToken,
    endpoint_path: PathBuf,
    pid: u32,
    pub port: u16,
    runtime: Option<Runtime>,
}

impl BackendService {
    pub fn start(home_root: PathBuf, inbox: EventInbox) -> anyhow::Result<Self> {
        #[allow(deprecated)]
        let _ = rustls::crypto::ring::default_provider().install_default();
        let store = DesktopStore::new(home_root.clone()).context("init DesktopStore")?;

        let std_listener =
            std::net::TcpListener::bind("127.0.0.1:0").context("bind loopback daemon listener")?;
        std_listener
            .set_nonblocking(true)
            .context("set loopback listener nonblocking")?;
        let port = std_listener.local_addr()?.port();

        let desktop_rt = DesktopRuntime::new(store, port);
        let cancel = CancellationToken::new();

        let mut tok_bytes = [0u8; 24];
        rand::thread_rng().fill_bytes(&mut tok_bytes);
        let local_auth_token = hex::encode(tok_bytes);

        let pid = std::process::id();
        let endpoint_path = home_root.join("daemon-endpoint.json");
        let started_unix = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0);
        let _ = std::fs::write(
            &endpoint_path,
            serde_json::to_string_pretty(&json!({
                "host": "127.0.0.1",
                "port": port,
                "token": local_auth_token,
                "pid": pid,
                "client": "fognas-native",
                "startedAtUnix": started_unix,
            }))
            .unwrap_or_default(),
        );

        let tokio_rt = Builder::new_multi_thread()
            .worker_threads(4)
            .thread_name("fognas-backend")
            .enable_all()
            .build()
            .context("build Tokio backend runtime")?;

        let handle = tokio_rt.handle().clone();

        // 1. In-process loopback Axum daemon & Range media server (scripts like sync_via_fognas_exe.py talk here)
        {
            let rt_http = Arc::clone(&desktop_rt);
            let tok_http = local_auth_token.clone();
            let c_http = cancel.clone();
            tokio_rt.spawn(async move {
                let Ok(listener) = tokio::net::TcpListener::from_std(std_listener) else {
                    return;
                };
                let router = build_desktop_daemon_router(rt_http, tok_http);
                let _ = axum::serve(listener, router)
                    .with_graceful_shutdown(async move {
                        c_http.cancelled().await;
                    })
                    .await;
            });
        }

        // 2. Background 15s heartbeat + download poll loops
        {
            let rt_bg = Arc::clone(&desktop_rt);
            let c_bg = cancel.clone();
            tokio_rt.spawn(async move {
                rt_bg.spawn_background_loops(c_bg);
            });
        }

        // 3. Immediate local state snapshot + initial heartbeat & workspace sync (only when configured)
        {
            let rt_init = Arc::clone(&desktop_rt);
            let inbox_init = inbox.clone();
            let c_init = cancel.clone();
            tokio_rt.spawn(async move {
                inbox_init.push(BackendEvent::StateSnapshot(rt_init.get_full_state()));
                if !rt_init.is_configured() {
                    return;
                }
                tokio::select! {
                    _ = c_init.cancelled() => return,
                    _ = async {
                        let _ = rt_init.send_heartbeat().await;
                        let _ = rt_init.sync_workspace().await;
                    } => {}
                }
                inbox_init.push(BackendEvent::StateSnapshot(rt_init.get_full_state()));
            });
        }

        // 4. Coalesced EventBus -> UI push (~7 Hz cap while transferring, 0 Hz when idle)
        {
            let rt_ev = Arc::clone(&desktop_rt);
            let mut rx = desktop_rt.events.subscribe();
            let c_ev = cancel.clone();
            let inbox_ev = inbox.clone();
            tokio_rt.spawn(async move {
                let mut last_push = Instant::now() - Duration::from_secs(1);
                let mut pending_flush = false;
                let mut ticker = tokio::time::interval(Duration::from_millis(160));
                ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);

                loop {
                    tokio::select! {
                        _ = c_ev.cancelled() => break,
                        res = rx.recv() => {
                            match res {
                                Ok(ev) => {
                                    if ev.event_type == "transfer_completed" {
                                        inbox_ev.push(BackendEvent::TransferCompleted);
                                    }
                                    if last_push.elapsed() >= Duration::from_millis(140) {
                                        last_push = Instant::now();
                                        pending_flush = false;
                                        inbox_ev.push(BackendEvent::StateSnapshot(rt_ev.get_full_state()));
                                    } else {
                                        pending_flush = true;
                                    }
                                }
                                Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => {
                                    pending_flush = true;
                                }
                                Err(tokio::sync::broadcast::error::RecvError::Closed) => break,
                            }
                        }
                        _ = ticker.tick(), if pending_flush => {
                            pending_flush = false;
                            last_push = Instant::now();
                            inbox_ev.push(BackendEvent::StateSnapshot(rt_ev.get_full_state()));
                        }
                    }
                }
            });
        }

        // 5. Command dispatcher (UI -> Tokio)
        let (tx, mut cmd_rx) = mpsc::unbounded_channel::<BackendCommand>();
        {
            let rt_cmd = Arc::clone(&desktop_rt);
            let c_cmd = cancel.clone();
            let h_cmd = handle.clone();
            let inbox_cmd = inbox.clone();
            tokio_rt.spawn(async move {
                loop {
                    tokio::select! {
                        _ = c_cmd.cancelled() => break,
                        maybe_cmd = cmd_rx.recv() => {
                            let Some(cmd) = maybe_cmd else { break; };
                            let rt = Arc::clone(&rt_cmd);
                            let h = h_cmd.clone();
                            let out = inbox_cmd.clone();
                            match cmd {
                                BackendCommand::RequestSnapshot => {
                                    out.push(BackendEvent::StateSnapshot(rt.get_full_state()));
                                }
                                BackendCommand::SyncWorkspace => {
                                    if !rt.is_configured() {
                                        out.push(BackendEvent::StateSnapshot(rt.get_full_state()));
                                        out.push(BackendEvent::Toast {
                                            level: "info",
                                            message: "尚未绑定控制面，请先在设置中填写配置".into(),
                                        });
                                        continue;
                                    }
                                    h.spawn(async move {
                                        match rt.sync_workspace().await {
                                            Ok(val) => {
                                                out.push(BackendEvent::StateSnapshot(val));
                                                out.push(BackendEvent::Toast { level: "ok", message: "工作区已同步".into() });
                                            }
                                            Err(e) => {
                                                out.push(BackendEvent::Toast { level: "err", message: format!("同步失败: {e:#}") });
                                            }
                                        }
                                    });
                                }
                                BackendCommand::PollNow => {
                                    h.spawn(async move {
                                        match rt.poll_once().await {
                                            Ok(_) => {
                                                out.push(BackendEvent::StateSnapshot(rt.get_full_state()));
                                                out.push(BackendEvent::Toast { level: "ok", message: "轮询完成".into() });
                                            }
                                            Err(e) => {
                                                out.push(BackendEvent::Toast { level: "err", message: format!("轮询失败: {e:#}") });
                                            }
                                        }
                                    });
                                }
                                BackendCommand::SetPaused(paused) => {
                                    let _ = rt.set_paused(paused);
                                    out.push(BackendEvent::StateSnapshot(rt.get_full_state()));
                                    out.push(BackendEvent::Toast {
                                        level: "info",
                                        message: if paused { "已暂停后台自动拉取" } else { "已恢复后台自动拉取" }.into(),
                                    });
                                }
                                BackendCommand::BrowseNas { seq, path } => {
                                    h.spawn(async move {
                                        let res = rt.browse_nas(&path).await.map_err(|e| format!("{e:#}"));
                                        out.push(BackendEvent::NasListed { seq, req_path: path, result: res });
                                    });
                                }
                                BackendCommand::StartUploads {
                                    file_paths,
                                    target_node_id,
                                    target_volume,
                                    target_account,
                                    target_folder,
                                    dest_label,
                                } => {
                                    h.spawn(async move {
                                        let payload = json!({
                                            "filePaths": file_paths,
                                            "targetNodeId": target_node_id,
                                            "targetVolume": target_volume,
                                            "targetAccount": target_account,
                                            "targetFolder": target_folder,
                                            "concurrency": 16,
                                        });
                                        let res = rt.start_uploads(payload).map_err(|e| format!("{e:#}"));
                                        out.push(BackendEvent::UploadSubmitted { dest_label, result: res });
                                        out.push(BackendEvent::StateSnapshot(rt.get_full_state()));
                                    });
                                }
                                BackendCommand::DispatchTransfer {
                                    content_hash,
                                    file_name,
                                } => {
                                    h.spawn(async move {
                                        match rt.dispatch_transfer(&content_hash, None).await {
                                            Ok(_) => {
                                                out.push(BackendEvent::StateSnapshot(rt.get_full_state()));
                                                out.push(BackendEvent::Toast {
                                                    level: "ok",
                                                    message: format!("已开始高速下载「{file_name}」到本机"),
                                                });
                                            }
                                            Err(e) => {
                                                out.push(BackendEvent::Toast {
                                                    level: "err",
                                                    message: format!("下载失败: {e:#}"),
                                                });
                                            }
                                        }
                                    });
                                }
                                BackendCommand::CancelTransfer(plan_id) => {
                                    let ok = rt.cancel_transfer(&plan_id);
                                    out.push(BackendEvent::TransferCancelled { plan_id, ok });
                                    out.push(BackendEvent::StateSnapshot(rt.get_full_state()));
                                }
                                BackendCommand::UpdateSettings(patch) => {
                                    let res = rt.update_settings(patch).map_err(|e| format!("{e:#}"));
                                    out.push(BackendEvent::SettingsSaved(res));
                                }
                                BackendCommand::DecodeLocalImage { path, max_dim } => {
                                    h.spawn_blocking(move || {
                                        let res = crate::media::heic::decode_image_file(&path, max_dim)
                                            .map_err(|e| format!("{e:#}"));
                                        out.push(BackendEvent::ImageDecoded(res));
                                    });
                                }
                            }
                        }
                    }
                }
            });
        }

        Ok(Self {
            tx,
            cancel,
            endpoint_path,
            pid,
            port,
            runtime: Some(tokio_rt),
        })
    }

    pub fn send(&self, cmd: BackendCommand) -> bool {
        self.tx.send(cmd).is_ok()
    }

    pub fn shutdown(&mut self) {
        self.cancel.cancel();
        if let Ok(raw) = std::fs::read_to_string(&self.endpoint_path) {
            if let Ok(val) = serde_json::from_str::<Value>(&raw) {
                if val.get("pid").and_then(Value::as_u64) == Some(self.pid as u64) {
                    let _ = std::fs::remove_file(&self.endpoint_path);
                }
            }
        }
        if let Some(rt) = self.runtime.take() {
            rt.shutdown_timeout(Duration::from_secs(2));
        }
    }
}

impl Drop for BackendService {
    fn drop(&mut self) {
        self.shutdown();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn backend_starts_isolates_tokio_and_shuts_down_cleanly() {
        let tmp = std::env::temp_dir().join(format!("fognas-native-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&tmp);
        std::fs::create_dir_all(&tmp).expect("mkdir tmp");

        assert!(
            tokio::runtime::Handle::try_current().is_err(),
            "caller thread must not have a Tokio runtime"
        );

        let inbox = EventInbox::new(Arc::new(|| {}));
        let mut svc = BackendService::start(tmp.clone(), inbox.clone()).expect("start BackendService");

        assert!(svc.port > 0);
        let ep = tmp.join("daemon-endpoint.json");
        assert!(ep.exists(), "daemon-endpoint.json must be written on start");

        // Verify SyncWorkspace on an unconfigured runtime never deadlocks and responds cleanly.
        assert!(svc.send(BackendCommand::SyncWorkspace));
        assert!(svc.send(BackendCommand::RequestSnapshot));
        let deadline = Instant::now() + Duration::from_secs(5);
        let mut got_snap = None;
        while Instant::now() < deadline {
            for ev in inbox.drain_all() {
                if let BackendEvent::StateSnapshot(v) = ev {
                    got_snap = Some(v);
                }
            }
            if got_snap.is_some() {
                break;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        let snap = got_snap.expect("expected StateSnapshot event");
        assert_eq!(snap["health"]["ok"].as_bool(), Some(true));
        assert_eq!(snap["health"]["port"].as_u64(), Some(svc.port as u64));

        svc.shutdown();
        assert!(!ep.exists(), "daemon-endpoint.json must be cleaned up on own PID shutdown");
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
