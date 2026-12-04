//! Full pure-Rust Desktop Daemon Runtime (`DesktopRuntime`) replacing Node.js `fognasd.cjs`.
//!
//! Powers BOTH:
//! - Tauri v2 native desktop shell (`desktop-tauri/`) in-process with ~35 MiB RAM
//! - Standalone HTTP/SSE daemon mode (`fognas-sidecar --mode daemon`)
//!
//! 100% state-file and wire compatible with the existing Preact UI (`desktop/src/desktop/renderer/`).

use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use fognas_proto::hash::DualHasher;
use fognas_proto::schema::DataPlaneStatusPayload;
use percent_encoding::{utf8_percent_encode, NON_ALPHANUMERIC};
use rand::RngCore;
use reqwest::{Certificate, Client};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use subtle::ConstantTimeEq;
use tokio_util::sync::CancellationToken;

use crate::downloads::utc_iso_now;
use crate::events::EventBus;
use crate::fetches::{execute_fetch, new_fetch_snapshot, FetchRequest, FetchStore, SessionRouter};
use crate::store::{
    public_drive_catalog_json, CompletedTransferRecord, DesktopStore, DriveFolderEntry,
    FileFingerprint, ReceiverConfig, StoredAutoBackupRule, StoredDriveCatalog,
};
use crate::uploader::{
    execute_upload_batch_with_hooks, preview_bundle_plan, BundlePlanPreview, UploadBatchRequest,
    UploadFileSpec, UploadTaskSnapshot,
};

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct DaemonLogEntry {
    pub id: u64,
    pub at: String,
    pub level: String,
    pub scope: String,
    pub message: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ActiveTransferSnapshot {
    pub plan_id: String,
    pub request_id: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub direction: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub target_label: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub source_url: Option<String>,
    pub file_name: String,
    pub content_hash: String,
    pub total_bytes: u64,
    pub downloaded_bytes: u64,
    pub progress_pct: f64,
    pub speed_mbps: f64,
    pub eta_seconds: Option<f64>,
    pub parallelism: usize,
    pub status: String,
    pub started_at: String,
    pub updated_at: String,
    pub reassigned_chunks: u64,
    pub hedges_started: u64,
    pub hedges_won: u64,
    pub resumed_chunks: u64,
    pub chunks: Vec<Value>,
    pub providers: Vec<Value>,
}

#[derive(Debug, Clone)]
pub struct PreviewMediaGrant {
    pub file_path: PathBuf,
    pub mime_type: String,
    pub expires_at_ms: u128,
}

struct RuntimeInner {
    config: ReceiverConfig,
    history: Vec<CompletedTransferRecord>,
    drive_catalog: StoredDriveCatalog,
    backup_rules: Vec<StoredAutoBackupRule>,
    devices: Vec<Value>,
    cloud_files: Vec<Value>,
    traffic: Option<Value>,
    active_transfers: HashMap<String, ActiveTransferSnapshot>,
    preview_tokens: HashMap<String, PreviewMediaGrant>,
    logs: Vec<DaemonLogEntry>,
    log_seq: u64,
    paused: bool,
    polling: bool,
    last_heartbeat_at: Option<String>,
    last_heartbeat_error: Option<String>,
    last_poll_at: Option<String>,
    last_poll_error: Option<String>,
    vault_fail_count: u32,
    vault_blocked_until_ms: u128,
}

pub struct DesktopRuntime {
    pub store: DesktopStore,
    pub port: u16,
    pub events: EventBus,
    pub upload_tasks: Arc<Mutex<HashMap<String, UploadTaskSnapshot>>>,
    pub fetches: FetchStore,
    pub session_router: Arc<SessionRouter>,
    pub cancel_tokens: Arc<Mutex<HashMap<String, CancellationToken>>>,
    started_at: Instant,
    started_at_unix: i64,
    release_sha256: String,
    dp_seq: AtomicU64,
    inner: Mutex<RuntimeInner>,
}

fn now_ms() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0)
}

fn unix_now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

fn current_binary_sha256() -> String {
    use std::io::Read;
    let Ok(exe) = std::env::current_exe() else {
        return "0".repeat(64);
    };
    let Ok(mut f) = fs::File::open(exe) else {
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
    let hex_hash = h.finalize().sha256_hex;
    if hex_hash.len() == 64 {
        hex_hash
    } else {
        "0".repeat(64)
    }
}

fn random_hex(bytes_len: usize) -> String {
    let mut buf = vec![0u8; bytes_len];
    rand::thread_rng().fill_bytes(&mut buf);
    hex::encode(buf)
}

fn normalize_control_url(raw: &str) -> anyhow::Result<String> {
    let trimmed = raw.trim().trim_end_matches('/');
    if !trimmed.starts_with("https://") && !trimmed.starts_with("http://") {
        anyhow::bail!("控制面地址必须以 https:// 或 http:// 开头");
    }
    Ok(trimmed.to_string())
}

fn build_desktop_node_id(device_name: &str, suffix: &str) -> String {
    let platform_tag = if cfg!(target_os = "macos") {
        "mac"
    } else if cfg!(windows) {
        "win"
    } else {
        "lin"
    };
    let mut lower = device_name.trim().to_ascii_lowercase();
    for prefix in [
        "fs-win-", "fs-mac-", "fs-lin-", "fs-cn-", "fs-us-", "fs-hk-", "fs-jp-", "fs-sg-", "fs-",
    ] {
        if let Some(rest) = lower.strip_prefix(prefix) {
            lower = rest.to_string();
            break;
        }
    }
    let mut slug: String = lower
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '-' {
                c
            } else {
                '-'
            }
        })
        .collect();
    while slug.contains("--") {
        slug = slug.replace("--", "-");
    }
    slug = slug.trim_matches('-').chars().take(32).collect();
    if slug.is_empty() {
        slug = "desktop".to_string();
    }
    let id = if suffix.is_empty() {
        format!("fs-{platform_tag}-{slug}")
    } else {
        format!("fs-{platform_tag}-{slug}-{suffix}")
    };
    id.chars().take(56).collect()
}

fn hash_vault_passcode(passcode: &str) -> String {
    let salt = random_hex(16);
    let derived = derive_passcode_key(passcode, &salt);
    format!("sha256i${salt}${}", hex::encode(derived))
}

fn derive_passcode_key(passcode: &str, salt: &str) -> [u8; 32] {
    let mut digest = Sha256::digest(format!("{salt}:{passcode}").as_bytes());
    for _ in 0..20_000 {
        let mut h = Sha256::new();
        h.update(digest);
        h.update(salt.as_bytes());
        digest = h.finalize();
    }
    let mut out = [0u8; 32];
    out.copy_from_slice(&digest);
    out
}

fn verify_vault_passcode_hash(passcode: &str, encoded: &str) -> bool {
    let parts: Vec<&str> = encoded.split('$').collect();
    if parts.len() != 3 || parts[0] != "sha256i" {
        return false;
    }
    let Ok(expected) = hex::decode(parts[2]) else {
        return false;
    };
    if expected.len() != 32 {
        return false;
    }
    let actual = derive_passcode_key(passcode, parts[1]);
    bool::from(actual.as_slice().ct_eq(&expected))
}

fn classify_local_preview(path: &Path) -> (&'static str, &'static str) {
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    match ext.as_str() {
        "mp4" | "m4v" => ("video", "video/mp4"),
        "webm" => ("video", "video/webm"),
        "mov" => ("video", "video/quicktime"),
        "ogv" => ("video", "video/ogg"),
        "mp3" => ("audio", "audio/mpeg"),
        "wav" => ("audio", "audio/wav"),
        "flac" => ("audio", "audio/flac"),
        "m4a" => ("audio", "audio/mp4"),
        "aac" => ("audio", "audio/aac"),
        "ogg" => ("audio", "audio/ogg"),
        "png" => ("image", "image/png"),
        "jpg" | "jpeg" => ("image", "image/jpeg"),
        "webp" => ("image", "image/webp"),
        "gif" => ("image", "image/gif"),
        "bmp" => ("image", "image/bmp"),
        "avif" => ("image", "image/avif"),
        "txt" | "md" | "markdown" | "json" | "log" | "csv" | "yml" | "yaml" | "toml" | "ini"
        | "xml" | "rs" | "ts" | "tsx" | "js" | "py" | "sh" => ("text", "text/plain; charset=utf-8"),
        _ => ("unsupported", "application/octet-stream"),
    }
}

fn collect_files_recursive(input_paths: &[String], max_files: usize) -> (Vec<(PathBuf, Vec<String>)>, usize) {
    let mut files = Vec::new();
    let mut skipped = 0usize;

    fn visit(
        target: &Path,
        depth: usize,
        rel_dirs: &[String],
        max_files: usize,
        files: &mut Vec<(PathBuf, Vec<String>)>,
        skipped: &mut usize,
    ) {
        if files.len() >= max_files || depth > 32 {
            *skipped += 1;
            return;
        }
        let Ok(meta) = fs::metadata(target) else {
            *skipped += 1;
            return;
        };
        if meta.is_file() {
            if meta.len() > 0 {
                files.push((target.to_path_buf(), rel_dirs.to_vec()));
            } else {
                *skipped += 1;
            }
            return;
        }
        if meta.is_dir() {
            let mut next_dirs = rel_dirs.to_vec();
            if let Some(name) = target.file_name().and_then(|n| n.to_str()) {
                let clean = name.trim();
                if !clean.is_empty() {
                    next_dirs.push(clean.to_string());
                }
            }
            if let Ok(entries) = fs::read_dir(target) {
                for entry in entries.flatten() {
                    if files.len() >= max_files {
                        *skipped += 1;
                        break;
                    }
                    visit(&entry.path(), depth + 1, &next_dirs, max_files, files, skipped);
                }
            } else {
                *skipped += 1;
            }
        }
    }

    for p in input_paths {
        let clean = p.trim();
        if !clean.is_empty() {
            visit(Path::new(clean), 0, &[], max_files, &mut files, &mut skipped);
        }
    }
    (files, skipped)
}

impl DesktopRuntime {
    pub fn new(store: DesktopStore, port: u16) -> Arc<Self> {
        let config = store.load_config();
        let history = store.load_history();
        let drive_catalog = store.load_drive_catalog();
        let backup_rules = store.load_backup_rules();

        Arc::new(Self {
            store,
            port,
            events: EventBus::new(256),
            upload_tasks: Arc::new(Mutex::new(HashMap::new())),
            fetches: Arc::default(),
            session_router: Arc::new(SessionRouter::default()),
            cancel_tokens: Arc::new(Mutex::new(HashMap::new())),
            started_at: Instant::now(),
            started_at_unix: unix_now(),
            release_sha256: current_binary_sha256(),
            dp_seq: AtomicU64::new(0),
            inner: Mutex::new(RuntimeInner {
                config,
                history,
                drive_catalog,
                backup_rules,
                devices: Vec::new(),
                cloud_files: Vec::new(),
                traffic: None,
                active_transfers: HashMap::new(),
                preview_tokens: HashMap::new(),
                logs: Vec::new(),
                log_seq: 1,
                paused: false,
                polling: false,
                last_heartbeat_at: None,
                last_heartbeat_error: None,
                last_poll_at: None,
                last_poll_error: None,
                vault_fail_count: 0,
                vault_blocked_until_ms: 0,
            }),
        })
    }

    pub fn add_log(&self, level: &str, scope: &str, message: impl Into<String>) {
        let entry = {
            let mut g = self.inner.lock().unwrap();
            let id = g.log_seq;
            g.log_seq += 1;
            let e = DaemonLogEntry {
                id,
                at: utc_iso_now(),
                level: level.to_string(),
                scope: scope.to_string(),
                message: message.into(),
            };
            g.logs.insert(0, e.clone());
            g.logs.truncate(200);
            e
        };
        self.events
            .emit("log", serde_json::to_value(&entry).unwrap_or_default());
    }

    pub fn is_configured(&self) -> bool {
        let g = self.inner.lock().unwrap();
        !g.config.control_url.trim().is_empty()
            && !g.config.node_id.trim().is_empty()
            && !g.config.node_token.trim().is_empty()
    }

    fn build_http_client(&self, timeout_secs: u64) -> anyhow::Result<Client> {
        let ca_path = {
            let g = self.inner.lock().unwrap();
            let p = PathBuf::from(g.config.provider_ca_path.trim());
            if p.is_file() { Some(p) } else { None }
        };
        let mut builder = Client::builder()
            .timeout(Duration::from_secs(timeout_secs))
            .redirect(reqwest::redirect::Policy::none())
            .user_agent(format!("FogNAS-Desktop-RS/{}", env!("CARGO_PKG_VERSION")));
        if !fognas_proto::use_system_proxy() {
            builder = builder.no_proxy();
        }
        if let Some(ca) = ca_path {
            if let Ok(pem) = fs::read(&ca) {
                if let Ok(certs) = Certificate::from_pem_bundle(&pem) {
                    for cert in certs {
                        builder = builder.add_root_certificate(cert);
                    }
                }
            }
        }
        Ok(builder.build()?)
    }

    pub fn get_health(&self) -> Value {
        let g = self.inner.lock().unwrap();
        let configured = !g.config.control_url.trim().is_empty()
            && !g.config.node_id.trim().is_empty()
            && !g.config.node_token.trim().is_empty();
        let has_ca = !g.config.provider_ca_path.trim().is_empty()
            && Path::new(g.config.provider_ca_path.trim()).is_file();
        let agg_speed: f64 = g.active_transfers.values().map(|t| t.speed_mbps).sum();
        let completed_count = g
            .history
            .iter()
            .filter(|h| h.status == "completed")
            .count();
        let platform = if cfg!(windows) {
            "win32"
        } else if cfg!(target_os = "macos") {
            "darwin"
        } else {
            "linux"
        };

        json!({
            "ok": true,
            "service": "fognasd",
            "pid": std::process::id(),
            "port": self.port,
            "version": env!("CARGO_PKG_VERSION"),
            "buildHash": &self.release_sha256[..12.min(self.release_sha256.len())],
            "platform": platform,
            "arch": std::env::consts::ARCH,
            "uptimeSec": self.started_at.elapsed().as_secs(),
            "configured": configured,
            "polling": g.polling,
            "paused": g.paused,
            "controlUrl": g.config.control_url,
            "nodeId": g.config.node_id,
            "deviceName": g.config.device_name,
            "outputDir": g.config.output_dir,
            "hasProviderCa": has_ca,
            "lastHeartbeatAt": g.last_heartbeat_at,
            "lastHeartbeatError": g.last_heartbeat_error,
            "lastPollAt": g.last_poll_at,
            "lastPollError": g.last_poll_error,
            "activeCount": g.active_transfers.len(),
            "completedCount": completed_count,
            "aggregateSpeedMbps": (agg_speed * 100.0).round() / 100.0,
            "rustSidecarAvailable": true,
        })
    }

    pub fn get_full_state(&self) -> Value {
        let health = self.get_health();
        let g = self.inner.lock().unwrap();
        let mut safe_cfg = serde_json::to_value(&g.config).unwrap_or_else(|_| json!({}));
        let tok = &g.config.node_token;
        let preview = if tok.len() > 10 {
            format!("{}…{}", &tok[..6], &tok[tok.len() - 4..])
        } else if !tok.is_empty() {
            "••••".into()
        } else {
            String::new()
        };
        if let Some(map) = safe_cfg.as_object_mut() {
            map.remove("nodeToken");
            map.insert("hasNodeToken".into(), json!(!tok.is_empty()));
            map.insert("nodeTokenPreview".into(), json!(preview));
        }

        let public_rules: Vec<Value> = g
            .backup_rules
            .iter()
            .map(|r| {
                let mut v = serde_json::to_value(r).unwrap_or_else(|_| json!({}));
                if let Some(m) = v.as_object_mut() {
                    m.remove("syncedFingerprints");
                    m.insert("syncedFilesCount".into(), json!(r.synced_fingerprints.len()));
                }
                v
            })
            .collect();

        let mut active: Vec<ActiveTransferSnapshot> = g.active_transfers.values().cloned().collect();
        active.sort_by(|a, b| b.started_at.cmp(&a.started_at));

        json!({
            "health": health,
            "config": safe_cfg,
            "devices": g.devices,
            "cloudFiles": g.cloud_files,
            "driveCatalog": public_drive_catalog_json(&g.drive_catalog),
            "backupRules": public_rules,
            "traffic": g.traffic,
            "activeTransfers": active,
            "history": g.history,
            "logs": g.logs,
        })
    }

    fn emit_snapshot(&self) {
        self.events.emit("snapshot", self.get_full_state());
    }

    pub fn set_paused(&self, paused: bool) -> Value {
        {
            let mut g = self.inner.lock().unwrap();
            g.paused = paused;
        }
        self.add_log("info", "daemon", if paused { "已暂停自动拉取" } else { "已恢复自动拉取" });
        self.emit_snapshot();
        self.get_health()
    }

    pub fn minimize_to_tray(&self) -> bool {
        self.inner.lock().unwrap().config.minimize_to_tray
    }

    pub fn update_settings(&self, patch: Value) -> anyhow::Result<Value> {
        if let Some(pem) = patch.get("providerCaPem").and_then(Value::as_str) {
            if !pem.trim().is_empty() {
                let saved = self.store.save_provider_ca_pem(pem)?;
                let mut g = self.inner.lock().unwrap();
                g.config.provider_ca_path = saved.to_string_lossy().to_string();
            }
        }
        {
            let mut g = self.inner.lock().unwrap();
            if let Some(s) = patch.get("controlUrl").and_then(Value::as_str) {
                g.config.control_url = s.trim().trim_end_matches('/').to_string();
            }
            if let Some(s) = patch.get("nodeId").and_then(Value::as_str) {
                g.config.node_id = s.trim().to_string();
            }
            if let Some(s) = patch.get("nodeToken").and_then(Value::as_str) {
                if !s.trim().is_empty() {
                    g.config.node_token = s.trim().to_string();
                }
            }
            if let Some(s) = patch.get("outputDir").and_then(Value::as_str) {
                if !s.trim().is_empty() {
                    g.config.output_dir = s.trim().to_string();
                }
            }
            if let Some(s) = patch.get("defaultTargetNodeId").and_then(Value::as_str) {
                g.config.default_target_node_id = s.trim().to_string();
            }
            if let Some(s) = patch.get("defaultTargetLabel").and_then(Value::as_str) {
                g.config.default_target_label = s.trim().to_string();
            }
            if let Some(n) = patch.get("pollIntervalSec").and_then(Value::as_u64) {
                g.config.poll_interval_sec = n.clamp(3, 120);
            }
            if let Some(n) = patch.get("maxConcurrentPlans").and_then(Value::as_u64) {
                g.config.max_concurrent_plans = n as usize;
            }
            if let Some(n) = patch.get("maxConcurrentUploads").and_then(Value::as_u64) {
                g.config.max_concurrent_uploads = n as usize;
            }
            if let Some(b) = patch.get("useRustSidecar").and_then(Value::as_bool) {
                g.config.use_rust_sidecar = b;
            }
            if let Some(b) = patch.get("enableMicroBundles").and_then(Value::as_bool) {
                g.config.enable_micro_bundles = b;
            }
            if let Some(b) = patch.get("dynamicScheduling").and_then(Value::as_bool) {
                g.config.dynamic_scheduling = b;
            }
            if let Some(b) = patch.get("preserveFilename").and_then(Value::as_bool) {
                g.config.preserve_filename = b;
            }
            if let Some(s) = patch.get("theme").and_then(Value::as_str) {
                g.config.theme = s.trim().to_string();
            }
            if let Some(s) = patch.get("deviceName").and_then(Value::as_str) {
                if !s.trim().is_empty() {
                    g.config.device_name = s.trim().to_string();
                }
            }
            if let Some(b) = patch.get("minimizeToTray").and_then(Value::as_bool) {
                g.config.minimize_to_tray = b;
            }
            self.store.save_config(&g.config)?;
        }
        self.emit_snapshot();
        Ok(self.get_full_state())
    }

    pub async fn onboard_bundle(self: &Arc<Self>, payload: Value) -> anyhow::Result<Value> {
        let control_url = normalize_control_url(
            payload
                .get("controlUrl")
                .and_then(Value::as_str)
                .unwrap_or(""),
        )?;
        let node_id = payload
            .get("nodeId")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        let node_token = payload
            .get("nodeToken")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        if node_id.is_empty() || node_token.is_empty() {
            anyhow::bail!("节点 ID 和节点令牌 (node_token) 不能为空");
        }

        let mut ca_fetched = false;
        let mut ca_path = self.inner.lock().unwrap().config.provider_ca_path.clone();
        if let Some(pem) = payload.get("providerCaPem").and_then(Value::as_str) {
            if !pem.trim().is_empty() {
                ca_path = self
                    .store
                    .save_provider_ca_pem(pem)?
                    .to_string_lossy()
                    .to_string();
                ca_fetched = true;
            }
        }

        let http = self.build_http_client(15)?;
        let self_resp = http
            .get(format!("{control_url}/api/nodes/self"))
            .header("X-Node-Token", &node_token)
            .send()
            .await?;
        if !self_resp.status().is_success() {
            anyhow::bail!("节点令牌校验失败: HTTP {}", self_resp.status());
        }
        let self_json: Value = self_resp.json().await.unwrap_or_else(|_| json!({}));
        let verified_id = self_json
            .get("node_id")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .map(|s| s.trim().to_string())
            .unwrap_or(node_id);

        if !ca_fetched {
            if let Ok(ca_resp) = http
                .get(format!("{control_url}/api/transfers/provider-ca"))
                .header("X-Node-Token", &node_token)
                .send()
                .await
            {
                if ca_resp.status().is_success() {
                    if let Ok(val) = ca_resp.json::<Value>().await {
                        if let Some(pem) = val.get("ca_pem").and_then(Value::as_str) {
                            if let Ok(saved) = self.store.save_provider_ca_pem(pem) {
                                ca_path = saved.to_string_lossy().to_string();
                                ca_fetched = true;
                            }
                        }
                    }
                }
            }
        }

        {
            let mut g = self.inner.lock().unwrap();
            g.config.control_url = control_url;
            g.config.node_id = verified_id.clone();
            g.config.node_token = node_token;
            g.config.provider_ca_path = ca_path;
            if let Some(dn) = payload.get("deviceName").and_then(Value::as_str) {
                if !dn.trim().is_empty() {
                    g.config.device_name = dn.trim().to_string();
                }
            } else {
                g.config.device_name = verified_id.clone();
            }
            if let Some(out) = payload.get("outputDir").and_then(Value::as_str) {
                if !out.trim().is_empty() {
                    g.config.output_dir = out.trim().to_string();
                }
            }
            self.store.save_config(&g.config)?;
        }

        let _ = self.send_heartbeat().await;
        let _ = self.sync_workspace().await;
        let note = if ca_fetched {
            format!("已验证节点 {verified_id} 并同步 Provider CA 证书")
        } else {
            format!("已验证节点 {verified_id}")
        };
        self.add_log("info", "onboard", &note);
        Ok(json!({ "note": note, "state": self.get_full_state() }))
    }

    pub async fn onboard_account(self: &Arc<Self>, payload: Value) -> anyhow::Result<Value> {
        let control_url = normalize_control_url(
            payload
                .get("controlUrl")
                .and_then(Value::as_str)
                .unwrap_or(""),
        )?;
        let username = payload
            .get("username")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        let password = payload
            .get("password")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        if username.is_empty() || password.is_empty() {
            anyhow::bail!("请输入控制面管理员用户名和密码");
        }

        let http = self.build_http_client(15)?;
        let login_resp = http
            .post(format!("{control_url}/api/auth/login"))
            .json(&json!({ "username": username, "password": password }))
            .send()
            .await?;
        if !login_resp.status().is_success() {
            anyhow::bail!("控制面账号登录失败: HTTP {}", login_resp.status());
        }
        let login_json: Value = login_resp.json().await?;
        let admin_jwt = login_json
            .get("access_token")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        if admin_jwt.is_empty() {
            anyhow::bail!("登录成功但未返回访问令牌");
        }

        let device_name = payload
            .get("deviceName")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| self.inner.lock().unwrap().config.device_name.clone());
        let region = payload
            .get("region")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or("cn-desktop")
            .to_string();

        let register_once = |candidate_id: String| {
            let http = http.clone();
            let control_url = control_url.clone();
            let admin_jwt = admin_jwt.clone();
            let device_name = device_name.clone();
            let region = region.clone();
            async move {
                let cpu_cores = std::thread::available_parallelism()
                    .map(|n| n.get())
                    .unwrap_or(4);
                let resp = http
                    .post(format!("{control_url}/api/nodes/"))
                    .bearer_auth(&admin_jwt)
                    .json(&json!({
                        "node_id": candidate_id,
                        "name": device_name,
                        "ip_address": "127.0.0.1",
                        "region": region,
                        "role": "consumer",
                        "roles": "consumer",
                        "capabilities": "http_range_consumer,direct_https,dynamic_chunk_reassignment",
                        "os_name": format!("{} {}", std::env::consts::OS, std::env::consts::ARCH),
                        "architecture": std::env::consts::ARCH,
                        "cpu_cores": cpu_cores,
                        "agent_version": format!("fognas-desktop-rs-{}", env!("CARGO_PKG_VERSION")),
                        "tags": format!("desktop,rust,{}", std::env::consts::OS),
                        "priority": 0,
                    }))
                    .send()
                    .await?;
                let status = resp.status();
                let val: Value = resp.json().await.unwrap_or_else(|_| json!({}));
                Ok::<(reqwest::StatusCode, Value), anyhow::Error>((status, val))
            }
        };

        let mut node_id = build_desktop_node_id(&device_name, "");
        let (mut status, mut body) = register_once(node_id.clone()).await?;
        if status == reqwest::StatusCode::CONFLICT {
            node_id = build_desktop_node_id(&device_name, &random_hex(2));
            let res = register_once(node_id.clone()).await?;
            status = res.0;
            body = res.1;
        }
        if !status.is_success() {
            anyhow::bail!("注册桌面设备失败: HTTP {status}");
        }
        let node_token = body
            .get("access_token")
            .or_else(|| body.get("node_token"))
            .or_else(|| body.get("token"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        if node_token.is_empty() {
            anyhow::bail!("注册成功但未返回节点令牌");
        }

        self.onboard_bundle(json!({
            "controlUrl": control_url,
            "nodeId": node_id,
            "nodeToken": node_token,
            "deviceName": device_name,
            "outputDir": payload.get("outputDir"),
            "providerCaPem": payload.get("providerCaPem"),
        }))
        .await
    }

    pub async fn send_heartbeat(&self) -> anyhow::Result<Value> {
        let (control_url, node_token) = {
            let g = self.inner.lock().unwrap();
            if g.config.control_url.trim().is_empty() || g.config.node_token.trim().is_empty() {
                return Ok(self.get_health());
            }
            (
                g.config.control_url.trim_end_matches('/').to_string(),
                g.config.node_token.clone(),
            )
        };
        let http = self.build_http_client(12)?;
        let cpu_cores = std::thread::available_parallelism()
            .map(|n| n.get())
            .unwrap_or(4);
        let hb_res = http
            .post(format!("{control_url}/api/nodes/heartbeat"))
            .header("X-Node-Token", &node_token)
            .json(&json!({
                "cpu_cores": cpu_cores,
                "os_name": format!("{} {}", std::env::consts::OS, std::env::consts::ARCH),
                "architecture": std::env::consts::ARCH,
                "agent_version": format!("fognas-desktop-rs-{}", env!("CARGO_PKG_VERSION")),
                "roles": "consumer",
                "capabilities": "heartbeat,http_range_consumer,direct_https,relay_v2",
            }))
            .send()
            .await;

        match hb_res {
            Ok(r) if r.status().is_success() => {
                let mut g = self.inner.lock().unwrap();
                g.last_heartbeat_at = Some(utc_iso_now());
                g.last_heartbeat_error = None;
            }
            Ok(r) => {
                let mut g = self.inner.lock().unwrap();
                g.last_heartbeat_error = Some(format!("HTTP {}", r.status()));
            }
            Err(e) => {
                let mut g = self.inner.lock().unwrap();
                g.last_heartbeat_error = Some(e.to_string());
            }
        }

        // Report data-plane consumer liveness (64-hex binary SHA-256!)
        let seq = self.dp_seq.fetch_add(1, Ordering::AcqRel) + 1;
        let dp_payload = DataPlaneStatusPayload {
            sequence: seq,
            release_sha256: self.release_sha256.clone(),
            process_id: std::process::id(),
            process_started_at_unix: self.started_at_unix,
            observed_at_unix: unix_now(),
            modes: vec!["consumer".into()],
            reported_up: true,
            provider_status: "disabled".into(),
            consumer_status: "healthy".into(),
            promotion_status: "active".into(),
        };
        let _ = http
            .put(format!("{control_url}/api/nodes/self/data-plane-status"))
            .header("X-Node-Token", &node_token)
            .json(&dp_payload)
            .send()
            .await;

        Ok(self.get_health())
    }

    pub async fn sync_workspace(&self) -> anyhow::Result<Value> {
        let (control_url, node_token, preferred_target, default_label) = {
            let g = self.inner.lock().unwrap();
            if g.config.control_url.trim().is_empty() || g.config.node_token.trim().is_empty() {
                return Ok(self.get_full_state());
            }
            (
                g.config.control_url.trim_end_matches('/').to_string(),
                g.config.node_token.clone(),
                g.config.default_target_node_id.clone(),
                g.config.default_target_label.clone(),
            )
        };
        let http = self.build_http_client(12)?;
        let f_dev = http
            .get(format!("{control_url}/api/desktop/devices"))
            .header("X-Node-Token", &node_token)
            .send();
        let f_files = http
            .get(format!("{control_url}/api/desktop/files?limit=200"))
            .header("X-Node-Token", &node_token)
            .send();
        let f_traffic = http
            .get(format!("{control_url}/api/desktop/traffic?days=7"))
            .header("X-Node-Token", &node_token)
            .send();
        let (r_dev, r_files, r_traffic) = tokio::join!(f_dev, f_files, f_traffic);

        let mapped_devices = match r_dev {
            Ok(r) if r.status().is_success() => r
                .json::<Vec<Value>>()
                .await
                .ok()
                .map(|rows| {
                    rows.into_iter()
                        .map(|row| {
                            let nid = row["node_id"].as_str().unwrap_or("").to_string();
                            let is_def = if !preferred_target.is_empty() {
                                nid == preferred_target
                            } else {
                                row["is_default_target"].as_bool().unwrap_or(false)
                            };
                            json!({
                                "nodeId": nid,
                                "name": row["name"].as_str().unwrap_or(""),
                                "kind": row["kind"].as_str().unwrap_or("linux"),
                                "online": row["online"].as_bool().unwrap_or(false),
                                "isCurrentDevice": row["is_current_device"].as_bool().unwrap_or(false),
                                "isDefaultTarget": is_def,
                                "storageFreeGb": row.get("storage_free_gb").and_then(Value::as_f64),
                                "storageTotalGb": row.get("storage_total_gb").and_then(Value::as_f64),
                                "lastSeenAt": row["last_seen_at"].as_str().unwrap_or(""),
                            })
                        })
                        .collect::<Vec<Value>>()
                }),
            _ => None,
        };

        let mapped_files = match r_files {
            Ok(r) if r.status().is_success() => r
                .json::<Vec<Value>>()
                .await
                .ok()
                .map(|rows| {
                    rows.into_iter()
                        .map(|row| {
                            json!({
                                "contentHash": row["content_hash"].as_str().unwrap_or(""),
                                "fileName": row["file_name"].as_str().unwrap_or(""),
                                "sizeBytes": row["size_bytes"].as_u64().unwrap_or(0),
                                "updatedAt": row["updated_at"].as_str().unwrap_or(&utc_iso_now()),
                                "storedOnLabel": row["stored_on_label"].as_str().unwrap_or(&default_label),
                                "category": row["category"].as_str().unwrap_or("other"),
                                "available": row.get("available").and_then(Value::as_bool).unwrap_or(true),
                                "landed": row.get("landed").and_then(Value::as_bool),
                                "landedNodeId": row.get("landed_node_id").cloned().unwrap_or(Value::Null),
                                "landedAt": row.get("landed_at").cloned().unwrap_or(Value::Null),
                                "libraryPath": row.get("library_path").cloned().unwrap_or(Value::Null),
                            })
                        })
                        .collect::<Vec<Value>>()
                }),
            _ => None,
        };

        let mapped_traffic = match r_traffic {
            Ok(r) if r.status().is_success() => r.json::<Value>().await.ok().map(|raw| {
                let daily = raw["daily"]
                    .as_array()
                    .map(|arr| {
                        arr.iter()
                            .map(|d| {
                                json!({
                                    "date": d["date"].as_str().unwrap_or(""),
                                    "label": d["label"].as_str().unwrap_or(""),
                                    "bytes": d["bytes"].as_u64().unwrap_or(0),
                                    "gb": d["gb"].as_f64().unwrap_or(0.0),
                                    "transfers": d["transfers"].as_u64().unwrap_or(0),
                                    "avgMbps": d["avg_mbps"].as_f64().unwrap_or(0.0),
                                })
                            })
                            .collect::<Vec<Value>>()
                    })
                    .unwrap_or_default();
                json!({
                    "days": raw["days"].as_u64().unwrap_or(7),
                    "totalBytes": raw["total_bytes"].as_u64().unwrap_or(0),
                    "totalGb": raw["total_gb"].as_f64().unwrap_or(0.0),
                    "totalTransfers": raw["total_transfers"].as_u64().unwrap_or(0),
                    "avgMbps": raw["avg_mbps"].as_f64().unwrap_or(0.0),
                    "onlineDevices": raw["online_devices"].as_u64().unwrap_or(0),
                    "totalDevices": raw["total_devices"].as_u64().unwrap_or(0),
                    "daily": daily,
                })
            }),
            _ => None,
        };

        {
            let mut g = self.inner.lock().unwrap();
            if let Some(d) = mapped_devices {
                g.devices = d;
            }
            if let Some(f) = mapped_files {
                g.cloud_files = f;
            }
            if let Some(t) = mapped_traffic {
                g.traffic = Some(t);
            }
        }
        self.emit_snapshot();
        Ok(self.get_full_state())
    }

    pub async fn browse_nas(&self, raw_path: &str) -> anyhow::Result<Value> {
        let (control_url, node_token) = {
            let g = self.inner.lock().unwrap();
            if g.config.control_url.trim().is_empty() || g.config.node_token.trim().is_empty() {
                anyhow::bail!("接收端尚未完成配置");
            }
            (
                g.config.control_url.trim_end_matches('/').to_string(),
                g.config.node_token.clone(),
            )
        };
        let clean = raw_path.trim().trim_matches('/');
        let encoded = utf8_percent_encode(clean, NON_ALPHANUMERIC).to_string();
        let http = self.build_http_client(30)?;
        let resp = http
            .get(format!("{control_url}/api/desktop/storage/browse?path={encoded}"))
            .header("X-Node-Token", &node_token)
            .send()
            .await?;
        if !resp.status().is_success() {
            anyhow::bail!("NAS 浏览失败: HTTP {}", resp.status());
        }
        Ok(resp.json().await?)
    }

    pub async fn dispatch_transfer(
        self: &Arc<Self>,
        content_hash: &str,
        target_node_id: Option<&str>,
    ) -> anyhow::Result<Value> {
        let (control_url, node_token, self_node_id, output_dir, provider_ca_path, known_name, known_size) = {
            let g = self.inner.lock().unwrap();
            if g.config.control_url.trim().is_empty() || g.config.node_token.trim().is_empty() {
                anyhow::bail!("当前设备尚未绑定控制面");
            }
            let known = g
                .cloud_files
                .iter()
                .find(|f| f["contentHash"].as_str() == Some(content_hash));
            let name = known
                .and_then(|f| f["fileName"].as_str())
                .filter(|s| !s.is_empty())
                .unwrap_or(content_hash)
                .to_string();
            let size = known.and_then(|f| f["sizeBytes"].as_u64()).unwrap_or(0);
            let ca = PathBuf::from(g.config.provider_ca_path.trim());
            (
                g.config.control_url.trim_end_matches('/').to_string(),
                g.config.node_token.clone(),
                g.config.node_id.clone(),
                PathBuf::from(g.config.output_dir.trim()),
                if ca.is_file() { Some(ca) } else { None },
                name,
                size,
            )
        };
        let target = target_node_id
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or(&self_node_id)
            .to_string();
        if target != self_node_id {
            anyhow::bail!("旧版 v1 远程推送已下线，请在目标设备上点击「下载到本机」通过 relay-v2 拉取");
        }

        if let Err(err) = fs::create_dir_all(&output_dir) {
            anyhow::bail!("无法创建本地下载目录 {}: {err}", output_dir.display());
        }

        let snap_init = new_fetch_snapshot(content_hash);
        let task_id = snap_init.task_id.clone();
        self.fetches
            .lock()
            .unwrap()
            .insert(task_id.clone(), snap_init);

        let now_iso = utc_iso_now();
        let active_snap = ActiveTransferSnapshot {
            plan_id: task_id.clone(),
            request_id: task_id.clone(),
            direction: Some("download".into()),
            target_label: Some("本机".into()),
            source_url: None,
            file_name: known_name.clone(),
            content_hash: content_hash.to_string(),
            total_bytes: known_size,
            downloaded_bytes: 0,
            progress_pct: 0.0,
            speed_mbps: 0.0,
            eta_seconds: None,
            parallelism: 1,
            status: "claiming".into(),
            started_at: now_iso.clone(),
            updated_at: now_iso,
            reassigned_chunks: 0,
            hedges_started: 0,
            hedges_won: 0,
            resumed_chunks: 0,
            chunks: Vec::new(),
            providers: Vec::new(),
        };
        self.inner
            .lock()
            .unwrap()
            .active_transfers
            .insert(task_id.clone(), active_snap);
        self.add_log("info", "fetch", format!("开始下载到本机：{known_name}"));
        self.emit_snapshot();

        let cancel = CancellationToken::new();
        self.cancel_tokens
            .lock()
            .unwrap()
            .insert(task_id.clone(), cancel.clone());

        let fetch_req = FetchRequest {
            control_url,
            node_id: self_node_id,
            node_token,
            content_hash: content_hash.to_string(),
            output_dir,
            provider_ca_path,
            control_ca_path: None,
            source_node_id: None,
        };

        let rt = Arc::clone(self);
        let bg_task_id = task_id.clone();
        let bg_hash = content_hash.to_string();
        let bg_name = known_name.clone();
        let bg_size = known_size;
        tokio::spawn(async move {
            let started = Instant::now();
            let done_signal = CancellationToken::new();
            let sync_done = done_signal.clone();
            let sync_rt = Arc::clone(&rt);
            let sync_tid = bg_task_id.clone();
            let sync_handle = tokio::spawn(async move {
                let mut ticker = tokio::time::interval(Duration::from_millis(250));
                loop {
                    tokio::select! {
                        _ = sync_done.cancelled() => break,
                        _ = ticker.tick() => {
                            let cur_fetch = sync_rt.fetches.lock().unwrap().get(&sync_tid).cloned();
                            if let Some(f) = cur_fetch {
                                let updated = {
                                    let mut g = sync_rt.inner.lock().unwrap();
                                    if let Some(a) = g.active_transfers.get_mut(&sync_tid) {
                                        if !f.file_name.is_empty() {
                                            a.file_name = f.file_name.clone();
                                        }
                                        if f.total_bytes > 0 {
                                            a.total_bytes = f.total_bytes;
                                        }
                                        a.downloaded_bytes = a.downloaded_bytes.max(f.done_bytes.min(a.total_bytes));
                                        a.progress_pct = if a.total_bytes > 0 {
                                            ((a.downloaded_bytes as f64 / a.total_bytes as f64) * 1000.0).round() / 10.0
                                        } else {
                                            0.0
                                        };
                                        a.speed_mbps = (f.speed_mbps * 100.0).round() / 100.0;
                                        a.eta_seconds = if f.speed_mbps > 0.0 && a.total_bytes > a.downloaded_bytes {
                                            Some((((a.total_bytes - a.downloaded_bytes) as f64 * 8.0) / (f.speed_mbps * 1_000_000.0)).round())
                                        } else {
                                            None
                                        };
                                        a.status = if f.status == "receiving" { "downloading".into() } else { "claiming".into() };
                                        a.updated_at = utc_iso_now();
                                        Some(a.clone())
                                    } else {
                                        None
                                    }
                                };
                                if let Some(u) = updated {
                                    sync_rt.events.emit("transfer_progress", serde_json::to_value(&u).unwrap_or_default());
                                }
                            }
                        }
                    }
                }
            });

            let result = execute_fetch(
                fetch_req,
                bg_task_id.clone(),
                Arc::clone(&rt.fetches),
                Arc::clone(&rt.session_router),
                cancel.clone(),
                Some(rt.events.clone()),
            )
            .await;

            done_signal.cancel();
            let _ = sync_handle.await;
            rt.cancel_tokens.lock().unwrap().remove(&bg_task_id);
            rt.inner.lock().unwrap().active_transfers.remove(&bg_task_id);

            let duration_ms = started.elapsed().as_millis().max(1) as u64;
            let size_bytes = if result.total_bytes > 0 { result.total_bytes } else { bg_size };
            let status = match result.status.as_str() {
                "completed" => "completed",
                "cancelled" => "cancelled",
                _ if cancel.is_cancelled() => "cancelled",
                _ => "failed",
            };
            let avg_mbps = if status == "completed" {
                (((size_bytes as f64) * 8.0 / (duration_ms as f64 / 1000.0) / 1_000_000.0) * 100.0).round() / 100.0
            } else {
                0.0
            };
            let final_name = if result.file_name.is_empty() { bg_name } else { result.file_name.clone() };
            let rec = CompletedTransferRecord {
                plan_id: bg_task_id.clone(),
                request_id: result.fetch_id.clone().unwrap_or(bg_task_id),
                direction: Some("download".into()),
                target_label: Some("本机".into()),
                source_url: None,
                file_name: final_name.clone(),
                saved_path: result.saved_path.clone().unwrap_or_default(),
                content_hash: bg_hash.clone(),
                actual_hash: if status == "completed" { bg_hash } else { String::new() },
                size_bytes,
                duration_ms,
                avg_mbps,
                status: status.into(),
                error_message: if status == "completed" {
                    None
                } else {
                    result.error.clone().or_else(|| if status == "cancelled" { Some("已取消".into()) } else { None })
                },
                completed_at: utc_iso_now(),
                reassigned_chunks: 0,
                hedges_won: 0,
                providers_used: HashMap::from([("relay_v2_fetch".into(), 1)]),
            };
            if let Ok(hist) = rt.store.append_history(rec.clone()) {
                rt.inner.lock().unwrap().history = hist;
            }
            if status == "completed" {
                rt.add_log(
                    "info",
                    "fetch",
                    format!("已下载到本机：{final_name} -> {} ({avg_mbps} Mbps)", rec.saved_path),
                );
            } else {
                rt.add_log(
                    "warn",
                    "fetch",
                    format!(
                        "下载 {final_name} {}",
                        if status == "cancelled" {
                            "已取消".to_string()
                        } else {
                            format!("失败：{}", rec.error_message.as_deref().unwrap_or("unknown"))
                        }
                    ),
                );
            }
            rt.events.emit("transfer_completed", serde_json::to_value(&rec).unwrap_or_default());
            rt.emit_snapshot();
        });

        Ok(json!({
            "requestId": task_id,
            "planId": Value::Null,
            "targetNodeId": target,
            "contentHash": content_hash,
            "fileName": known_name,
            "sizeBytes": known_size,
            "status": "fetching",
        }))
    }

    pub async fn get_external_nodes_readiness(&self) -> Value {
        let empty = json!({
            "supported": false,
            "directHttpsEnabled": true,
            "defaultTlsPort": 18444,
            "reverseRelayOrigin": "",
            "allowCnUploadProviders": false,
            "allowUserDeviceUploadProviders": false,
            "storagePools": [],
            "summary": {
                "totalProviders": 0,
                "readyProviders": 0,
                "uploadReadyProviders": 0,
                "unverifiedProviders": 0,
                "unauthorizedProviders": 0,
                "reverseRelayProviders": 0,
            },
            "nodes": [],
        });
        let (control_url, node_token) = {
            let g = self.inner.lock().unwrap();
            if g.config.control_url.trim().is_empty() || g.config.node_token.trim().is_empty() {
                return empty;
            }
            (
                g.config.control_url.trim_end_matches('/').to_string(),
                g.config.node_token.clone(),
            )
        };
        let Ok(http) = self.build_http_client(12) else {
            return empty;
        };
        let Ok(resp) = http
            .get(format!("{control_url}/api/desktop/external-nodes/readiness"))
            .header("X-Node-Token", &node_token)
            .send()
            .await
        else {
            return empty;
        };
        if !resp.status().is_success() {
            return empty;
        }
        let Ok(raw) = resp.json::<Value>().await else {
            return empty;
        };
        let pools: Vec<Value> = raw["storage_pools"]
            .as_array()
            .map(|a| {
                a.iter()
                    .map(|p| {
                        json!({
                            "poolId": p["pool_id"].as_str().unwrap_or(""),
                            "name": p["name"].as_str().unwrap_or(""),
                            "memberCount": p["member_count"].as_u64().unwrap_or(0),
                        })
                    })
                    .collect()
            })
            .unwrap_or_default();
        let nodes: Vec<Value> = raw["nodes"]
            .as_array()
            .map(|a| {
                a.iter()
                    .map(|n| {
                        json!({
                            "nodeId": n["node_id"].as_str().unwrap_or(""),
                            "name": n["name"].as_str().unwrap_or(""),
                            "region": n["region"].as_str().unwrap_or("--"),
                            "ipAddress": n["ip_address"].as_str().unwrap_or(""),
                            "tier": n["tier"].as_u64().unwrap_or(1),
                            "tags": n.get("tags").cloned().unwrap_or_else(|| json!([])),
                            "transportMode": n["transport_mode"].as_str().unwrap_or("direct_https"),
                            "heartbeatOnline": n["heartbeat_online"].as_bool().unwrap_or(false),
                            "storagePoolAuthorized": n["storage_pool_authorized"].as_bool().unwrap_or(false),
                            "poolIds": n.get("pool_ids").cloned().unwrap_or_else(|| json!([])),
                            "dataPlaneHealthy": n["data_plane_healthy"].as_bool().unwrap_or(false),
                            "dataPlaneStale": n["data_plane_stale"].as_bool().unwrap_or(false),
                            "providerStatus": n["provider_status"].as_str().unwrap_or("unknown"),
                            "providerVerifiedUp": n["provider_verified_up"].as_bool().unwrap_or(false),
                        })
                    })
                    .collect()
            })
            .unwrap_or_default();
        let s = &raw["summary"];
        json!({
            "supported": true,
            "directHttpsEnabled": raw["direct_https_enabled"].as_bool().unwrap_or(true),
            "defaultTlsPort": raw["default_tls_port"].as_u64().unwrap_or(18444),
            "reverseRelayOrigin": raw["reverse_relay_origin"].as_str().unwrap_or(""),
            "allowCnUploadProviders": raw["allow_cn_upload_providers"].as_bool().unwrap_or(false),
            "allowUserDeviceUploadProviders": raw["allow_user_device_upload_providers"].as_bool().unwrap_or(false),
            "storagePools": pools,
            "summary": {
                "totalProviders": s["total_providers"].as_u64().unwrap_or(nodes.len() as u64),
                "readyProviders": s["ready_providers"].as_u64().unwrap_or(0),
                "uploadReadyProviders": s["upload_ready_providers"].as_u64().unwrap_or(0),
                "unverifiedProviders": s["unverified_providers"].as_u64().unwrap_or(0),
                "unauthorizedProviders": s["unauthorized_providers"].as_u64().unwrap_or(0),
                "reverseRelayProviders": s["reverse_relay_providers"].as_u64().unwrap_or(0),
            },
            "nodes": nodes,
        })
    }

    /// Phase 3: Legacy v1 `/api/transfers/plans` polling is retired; desktop downloads run on
    /// demand via relay-v2 fetch (`dispatch_transfer`). Keep `/api/poll` responsive as a heartbeat.
    pub async fn poll_once(self: &Arc<Self>) -> anyhow::Result<Value> {
        let active = {
            let mut g = self.inner.lock().unwrap();
            if !g.paused && !g.config.control_url.trim().is_empty() && !g.config.node_token.trim().is_empty() {
                g.last_poll_at = Some(utc_iso_now());
                g.last_poll_error = None;
            }
            g.active_transfers.len()
        };
        Ok(json!({ "queued": 0, "active": active }))
    }

    pub fn plan_upload_bundles(&self, file_paths: &[String]) -> anyhow::Result<BundlePlanPreview> {
        let (files, _) = collect_files_recursive(file_paths, 50_000);
        let specs: Vec<UploadFileSpec> = files
            .into_iter()
            .map(|(p, dirs)| {
                let fname = p
                    .file_name()
                    .map(|n| n.to_string_lossy().to_string())
                    .unwrap_or_else(|| "file.bin".into());
                let rel = if dirs.is_empty() {
                    fname
                } else {
                    format!("{}/{fname}", dirs.join("/"))
                };
                UploadFileSpec {
                    local_path: p,
                    rel_path: rel,
                    target_folder: None,
                    target_volume: None,
                    target_account: None,
                }
            })
            .collect();
        preview_bundle_plan(
            &specs,
            fognas_proto::bundle::DEFAULT_SMALL_FILE_THRESHOLD,
            fognas_proto::bundle::DEFAULT_TARGET_BUNDLE_BYTES,
        )
    }

    /// Launch concurrent Rust uploads (FGMB Micro-Bundles + v2 Cut-Through Relay with v1 fallback).
    pub fn start_uploads(self: &Arc<Self>, payload: Value) -> anyhow::Result<Value> {
        if !self.is_configured() {
            anyhow::bail!("当前设备尚未绑定控制面，请先绑定");
        }
        let raw_paths: Vec<String> = payload
            .get("filePaths")
            .and_then(Value::as_array)
            .map(|a| {
                a.iter()
                    .filter_map(|v| v.as_str().map(ToOwned::to_owned))
                    .collect()
            })
            .unwrap_or_default();
        let (files, skipped) = collect_files_recursive(&raw_paths, 50_000);
        if files.is_empty() {
            anyhow::bail!("未找到可上传的非空文件");
        }

        let (cfg, target_node_id, target_label, base_folder) = {
            let g = self.inner.lock().unwrap();
            let tid = payload
                .get("targetNodeId")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .unwrap_or(&g.config.default_target_node_id)
                .to_string();
            let label = g
                .devices
                .iter()
                .find(|d| d["nodeId"].as_str() == Some(tid.as_str()))
                .and_then(|d| d["name"].as_str())
                .map(ToOwned::to_owned)
                .unwrap_or_else(|| g.config.default_target_label.clone());
            let explicit_folder = payload
                .get("targetFolder")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(ToOwned::to_owned);
            let tf_id = payload
                .get("targetFolderId")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty());
            let resolved_folder = explicit_folder
                .or_else(|| tf_id.and_then(|fid| resolve_folder_chain(&g.drive_catalog.folders, fid)));
            (g.config.clone(), tid, label, resolved_folder)
        };

        let enable_micro_bundles = payload
            .get("enableMicroBundles")
            .and_then(Value::as_bool)
            .unwrap_or(cfg.enable_micro_bundles);
        let chunk_conc = payload
            .get("concurrency")
            .and_then(Value::as_u64)
            .map(|v| v as usize)
            .unwrap_or(16);
        let max_conc_uploads = payload
            .get("maxConcurrentUploads")
            .and_then(Value::as_u64)
            .map(|v| v as usize)
            .unwrap_or(cfg.max_concurrent_uploads);
        let explicit_volume = payload
            .get("targetVolume")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);
        let explicit_account = payload
            .get("targetAccount")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned);

        let mut total_bytes = 0u64;
        let specs: Vec<UploadFileSpec> = files
            .iter()
            .map(|(p, rel_dirs)| {
                if let Ok(m) = fs::metadata(p) {
                    total_bytes = total_bytes.saturating_add(m.len());
                }
                let fname = p
                    .file_name()
                    .map(|n| n.to_string_lossy().to_string())
                    .unwrap_or_else(|| "file.bin".into());
                let rel_path = if rel_dirs.is_empty() {
                    fname
                } else {
                    format!("{}/{fname}", rel_dirs.join("/"))
                };
                let folder = match (&base_folder, rel_dirs.is_empty()) {
                    (Some(b), true) => Some(b.clone()),
                    (Some(b), false) => Some(format!("{b}/{}", rel_dirs.join("/"))),
                    (None, true) => None,
                    (None, false) => Some(rel_dirs.join("/")),
                };
                UploadFileSpec {
                    local_path: p.clone(),
                    rel_path,
                    target_folder: folder,
                    target_volume: explicit_volume.clone(),
                    target_account: explicit_account.clone(),
                }
            })
            .collect();

        let batch_id = format!("rs_up_{}", random_hex(5));
        let now_iso = utc_iso_now();
        let snap = ActiveTransferSnapshot {
            plan_id: batch_id.clone(),
            request_id: batch_id.clone(),
            direction: Some("upload".into()),
            target_label: Some(target_label.clone()),
            source_url: None,
            file_name: if files.len() == 1 {
                files[0]
                    .0
                    .file_name()
                    .map(|n| n.to_string_lossy().to_string())
                    .unwrap_or_else(|| "upload.bin".into())
            } else {
                format!("Rust 并发上传 ({} 个文件)", files.len())
            },
            content_hash: String::new(),
            total_bytes,
            downloaded_bytes: 0,
            progress_pct: 0.0,
            speed_mbps: 0.0,
            eta_seconds: None,
            parallelism: cfg.max_concurrent_uploads,
            status: "uploading".into(),
            started_at: now_iso.clone(),
            updated_at: now_iso,
            reassigned_chunks: 0,
            hedges_started: 0,
            hedges_won: 0,
            resumed_chunks: 0,
            chunks: Vec::new(),
            providers: Vec::new(),
        };
        self.inner
            .lock()
            .unwrap()
            .active_transfers
            .insert(batch_id.clone(), snap);
        self.add_log(
            "info",
            "upload",
            format!(
                "启动 Rust 引擎上传 {} 个文件（微包裹={}，并发={}）-> {}",
                files.len(),
                if enable_micro_bundles { "开" } else { "关" },
                if cfg.max_concurrent_uploads == 0 {
                    "无限制".to_string()
                } else {
                    cfg.max_concurrent_uploads.to_string()
                },
                target_label
            ),
        );
        self.emit_snapshot();

        let ca_path = PathBuf::from(cfg.provider_ca_path.trim());
        let batch_req = UploadBatchRequest {
            control_url: cfg.control_url,
            node_token: cfg.node_token,
            target_node_id: target_node_id.clone(),
            provider_ca_path: if ca_path.is_file() { Some(ca_path) } else { None },
            enable_micro_bundles,
            small_file_threshold_bytes: fognas_proto::bundle::DEFAULT_SMALL_FILE_THRESHOLD,
            target_bundle_bytes: fognas_proto::bundle::DEFAULT_TARGET_BUNDLE_BYTES,
            max_concurrent_uploads: max_conc_uploads,
            chunk_concurrency_per_file: chunk_conc,
            files: specs,
        };

        let batch_cancel = CancellationToken::new();
        self.cancel_tokens
            .lock()
            .unwrap()
            .insert(batch_id.clone(), batch_cancel.clone());

        let return_batch_id = batch_id.clone();
        let rt = Arc::clone(self);
        let t_label = target_label.clone();
        let queued_count = files.len();
        tokio::spawn(async move {
            let started = Instant::now();
            // Dedicated per-batch task store so live 250ms progress sums only this batch's files
            let batch_store: Arc<Mutex<HashMap<String, UploadTaskSnapshot>>> = Arc::default();
            let done_signal = CancellationToken::new();
            let sync_done = done_signal.clone();
            let sync_rt = Arc::clone(&rt);
            let sync_store = Arc::clone(&batch_store);
            let sync_bid = batch_id.clone();
            let sync_handle = tokio::spawn(async move {
                let mut ticker = tokio::time::interval(Duration::from_millis(250));
                loop {
                    tokio::select! {
                        _ = sync_done.cancelled() => break,
                        _ = ticker.tick() => {
                            let (done_sum, total_sum, speed_sum, any_completing) = {
                                let map = sync_store.lock().unwrap();
                                if map.is_empty() {
                                    continue;
                                }
                                let mut d = 0u64;
                                let mut t = 0u64;
                                let mut sp = 0.0f64;
                                let mut comp = false;
                                for item in map.values() {
                                    d = d.saturating_add(item.done_bytes.min(item.total_bytes));
                                    t = t.saturating_add(item.total_bytes);
                                    if item.status == "uploading" {
                                        sp += item.speed_mbps;
                                    } else if item.status == "completing" {
                                        comp = true;
                                    }
                                }
                                (d, t, sp, comp)
                            };
                            let updated = {
                                let mut g = sync_rt.inner.lock().unwrap();
                                if let Some(a) = g.active_transfers.get_mut(&sync_bid) {
                                    if total_sum > 0 {
                                        a.total_bytes = total_sum;
                                    }
                                    a.downloaded_bytes = a.downloaded_bytes.max(done_sum.min(a.total_bytes));
                                    a.progress_pct = if a.total_bytes > 0 {
                                        ((a.downloaded_bytes as f64 / a.total_bytes as f64) * 1000.0).round() / 10.0
                                    } else {
                                        0.0
                                    };
                                    a.speed_mbps = (speed_sum * 100.0).round() / 100.0;
                                    a.eta_seconds = if speed_sum > 0.0 && a.total_bytes > a.downloaded_bytes {
                                        Some((((a.total_bytes - a.downloaded_bytes) as f64 * 8.0) / (speed_sum * 1_000_000.0)).round())
                                    } else {
                                        None
                                    };
                                    a.status = if any_completing && a.downloaded_bytes >= a.total_bytes {
                                        "verifying".into()
                                    } else {
                                        "uploading".into()
                                    };
                                    a.updated_at = utc_iso_now();
                                    Some(a.clone())
                                } else {
                                    None
                                }
                            };
                            if let Some(u) = updated {
                                sync_rt.events.emit("transfer_progress", serde_json::to_value(&u).unwrap_or_default());
                            }
                        }
                    }
                }
            });

            let res = tokio::select! {
                _ = batch_cancel.cancelled() => Err(anyhow::anyhow!("cancelled by user")),
                r = execute_upload_batch_with_hooks(
                    batch_req,
                    Arc::clone(&batch_store),
                    Some(Arc::clone(&rt.cancel_tokens)),
                    Some(rt.events.clone()),
                ) => r,
            };
            done_signal.cancel();
            let _ = sync_handle.await;
            {
                let finished = batch_store.lock().unwrap();
                let mut global = rt.upload_tasks.lock().unwrap();
                for (k, v) in finished.iter() {
                    global.insert(k.clone(), v.clone());
                }
            }
            rt.cancel_tokens.lock().unwrap().remove(&batch_id);
            rt.inner.lock().unwrap().active_transfers.remove(&batch_id);

            let elapsed_ms = started.elapsed().as_millis().max(1) as u64;
            let mut any_completed = false;
            match res {
                Ok(snaps) => {
                    for s in snaps {
                        let is_ok = s.status == "completed";
                        if is_ok {
                            any_completed = true;
                        }
                        let rec = CompletedTransferRecord {
                            plan_id: s.task_id.clone(),
                            request_id: batch_id.clone(),
                            direction: Some("upload".into()),
                            target_label: Some(t_label.clone()),
                            source_url: None,
                            file_name: s.display_name.clone(),
                            saved_path: String::new(),
                            content_hash: s.content_hash.clone().unwrap_or_default(),
                            actual_hash: s.content_hash.clone().unwrap_or_default(),
                            size_bytes: s.total_bytes,
                            duration_ms: elapsed_ms,
                            avg_mbps: s.speed_mbps,
                            status: if is_ok {
                                "completed".into()
                            } else if s.status == "cancelled" {
                                "cancelled".into()
                            } else {
                                "failed".into()
                            },
                            error_message: s.error,
                            completed_at: utc_iso_now(),
                            reassigned_chunks: 0,
                            hedges_won: 0,
                            providers_used: HashMap::new(),
                        };
                        if let Ok(hist) = rt.store.append_history(rec.clone()) {
                            rt.inner.lock().unwrap().history = hist;
                        }
                        if is_ok {
                            rt.events.emit("transfer_completed", serde_json::to_value(&rec).unwrap_or_default());
                        }
                    }
                    rt.add_log("info", "upload", format!("批次 {batch_id} 上传处理结束"));
                }
                Err(err) => {
                    rt.add_log("error", "upload", format!("批次 {batch_id} 失败: {err}"));
                }
            }
            if any_completed {
                let _ = rt.sync_workspace().await;
            }
            rt.emit_snapshot();
        });

        Ok(json!({
            "batchId": return_batch_id,
            "queued": queued_count,
            "skipped": skipped,
            "targetNodeId": target_node_id,
            "targetLabel": target_label,
            "engine": "rust_sidecar",
        }))
    }

    pub fn cancel_transfer(&self, id: &str) -> bool {
        let mut cancelled = false;
        if let Some(tok) = self.cancel_tokens.lock().unwrap().remove(id) {
            tok.cancel();
            cancelled = true;
        }
        // Also cancel child upload tasks if cancelling a batch
        if !cancelled {
            let guard = self.cancel_tokens.lock().unwrap();
            for (k, tok) in guard.iter() {
                if k == id {
                    tok.cancel();
                    cancelled = true;
                }
            }
        }
        if cancelled {
            self.add_log("warn", "transfer", format!("已取消任务 {id}"));
            self.emit_snapshot();
        }
        cancelled
    }

    pub fn update_drive_catalog(&self, patch: Value) -> anyhow::Result<Value> {
        {
            let mut g = self.inner.lock().unwrap();
            if let Some(v) = patch.get("folders") {
                if let Ok(folders) = serde_json::from_value(v.clone()) {
                    g.drive_catalog.folders = folders;
                }
            }
            if let Some(v) = patch.get("fileFolders") {
                if let Ok(map) = serde_json::from_value(v.clone()) {
                    g.drive_catalog.file_folders = map;
                }
            }
            if let Some(v) = patch.get("starredKeys") {
                if let Ok(keys) = serde_json::from_value(v.clone()) {
                    g.drive_catalog.starred_keys = keys;
                }
            }
            if let Some(v) = patch.get("fileAliases") {
                if let Ok(map) = serde_json::from_value(v.clone()) {
                    g.drive_catalog.file_aliases = map;
                }
            }
            if let Some(v) = patch.get("fileNotes") {
                if let Ok(map) = serde_json::from_value(v.clone()) {
                    g.drive_catalog.file_notes = map;
                }
            }
            if let Some(v) = patch.get("fileTags") {
                if let Ok(map) = serde_json::from_value(v.clone()) {
                    g.drive_catalog.file_tags = map;
                }
            }
            if let Some(v) = patch.get("trashedFiles") {
                if let Ok(map) = serde_json::from_value(v.clone()) {
                    g.drive_catalog.trashed_files = map;
                }
            }
            if let Some(v) = patch.get("purgedKeys") {
                if let Ok(keys) = serde_json::from_value(v.clone()) {
                    g.drive_catalog.purged_keys = keys;
                }
            }
            if let Some(v) = patch.get("vaultKeys") {
                if let Ok(keys) = serde_json::from_value(v.clone()) {
                    g.drive_catalog.vault_keys = keys;
                }
            }
            self.store.save_drive_catalog(&g.drive_catalog)?;
        }
        self.emit_snapshot();
        Ok(self.get_full_state())
    }

    pub fn setup_vault_passcode(
        &self,
        passcode: &str,
        current_passcode: Option<&str>,
    ) -> anyhow::Result<Value> {
        let clean = passcode.trim();
        if clean.len() < 4 || clean.len() > 32 {
            anyhow::bail!("隐藏空间口令长度需为 4 至 32 位");
        }
        {
            let mut g = self.inner.lock().unwrap();
            if let Some(existing) = g.drive_catalog.vault_passcode_hash.as_deref() {
                let supplied = current_passcode.unwrap_or("").trim();
                if !verify_vault_passcode_hash(supplied, existing) {
                    anyhow::bail!("当前隐藏空间口令不正确");
                }
            }
            g.drive_catalog.vault_passcode_hash = Some(hash_vault_passcode(clean));
            g.vault_fail_count = 0;
            g.vault_blocked_until_ms = 0;
            self.store.save_drive_catalog(&g.drive_catalog)?;
        }
        self.emit_snapshot();
        Ok(self.get_full_state())
    }

    pub fn verify_vault_passcode(&self, passcode: &str) -> anyhow::Result<Value> {
        let mut g = self.inner.lock().unwrap();
        let Some(existing) = g.drive_catalog.vault_passcode_hash.as_deref() else {
            anyhow::bail!("尚未设置隐藏空间口令");
        };
        let now = now_ms();
        if now < g.vault_blocked_until_ms {
            let wait_sec = ((g.vault_blocked_until_ms - now) + 999) / 1000;
            anyhow::bail!("口令尝试次数过多，请 {wait_sec} 秒后再试");
        }
        if !verify_vault_passcode_hash(passcode.trim(), existing) {
            g.vault_fail_count += 1;
            if g.vault_fail_count >= 5 {
                g.vault_blocked_until_ms = now + 30_000;
                g.vault_fail_count = 0;
                anyhow::bail!("口令连续错误 5 次，已临时锁定 30 秒");
            }
            let left = 5 - g.vault_fail_count;
            anyhow::bail!("隐藏空间口令不正确（还可尝试 {left} 次）");
        }
        g.vault_fail_count = 0;
        g.vault_blocked_until_ms = 0;
        Ok(json!({ "ok": true }))
    }

    pub fn auto_organize_drive(&self, _force: bool) -> anyhow::Result<Value> {
        let (moved_count, folder_count) = {
            let mut g = self.inner.lock().unwrap();
            let excluded: HashSet<String> = g
                .drive_catalog
                .trashed_files
                .keys()
                .chain(g.drive_catalog.purged_keys.iter())
                .chain(g.drive_catalog.vault_keys.iter())
                .cloned()
                .collect();
            let mut moved = 0usize;
            let cloud_snapshot = g.cloud_files.clone();
            for item in &cloud_snapshot {
                let key = item["contentHash"]
                    .as_str()
                    .filter(|s| !s.is_empty())
                    .or_else(|| item["fileName"].as_str())
                    .unwrap_or("")
                    .to_string();
                if key.is_empty()
                    || excluded.contains(&key)
                    || g.drive_catalog.file_folders.contains_key(&key)
                {
                    continue;
                }
                let cat_name = match item["category"].as_str().unwrap_or("other") {
                    "video" => "影音资料",
                    "document" => "文档与笔记",
                    "archive" => "归档压缩包",
                    _ => "其它文件",
                };
                let fid = ensure_folder(&mut g.drive_catalog.folders, cat_name);
                g.drive_catalog.file_folders.insert(key, fid);
                moved += 1;
            }
            g.drive_catalog.auto_organized_version = Some(1);
            let fcount = g.drive_catalog.folders.len();
            self.store.save_drive_catalog(&g.drive_catalog)?;
            (moved, fcount)
        };
        self.emit_snapshot();
        Ok(json!({
            "movedCount": moved_count,
            "folderCount": folder_count,
            "state": self.get_full_state(),
        }))
    }

    pub fn add_backup_rule(&self, payload: Value) -> anyhow::Result<Value> {
        let local_dir = payload
            .get("localDir")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        if local_dir.is_empty() || !Path::new(&local_dir).is_dir() {
            anyhow::bail!("请选择有效的本地文件夹");
        }
        {
            let mut g = self.inner.lock().unwrap();
            let label = payload
                .get("label")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(ToOwned::to_owned)
                .unwrap_or_else(|| {
                    Path::new(&local_dir)
                        .file_name()
                        .map(|n| n.to_string_lossy().to_string())
                        .unwrap_or_else(|| "自动备份".into())
                });
            let target_node_id = payload
                .get("targetNodeId")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .unwrap_or(&g.config.default_target_node_id)
                .to_string();
            let target_label = g.config.default_target_label.clone();
            let rule = StoredAutoBackupRule {
                id: format!("bak_{}", random_hex(5)),
                local_dir,
                label,
                target_node_id,
                target_label,
                target_folder_id: payload
                    .get("targetFolderId")
                    .and_then(Value::as_str)
                    .map(ToOwned::to_owned),
                interval_minutes: payload
                    .get("intervalMinutes")
                    .and_then(Value::as_u64)
                    .unwrap_or(30)
                    .clamp(5, 1440),
                enabled: payload.get("enabled").and_then(Value::as_bool).unwrap_or(true),
                ignore_hidden: payload
                    .get("ignoreHidden")
                    .and_then(Value::as_bool)
                    .unwrap_or(true),
                max_file_size_mb: payload
                    .get("maxFileSizeMb")
                    .and_then(Value::as_u64)
                    .unwrap_or(0),
                created_at: utc_iso_now(),
                last_scan_at: None,
                last_upload_count: 0,
                last_skipped_count: 0,
                last_error: None,
                total_backed_up_count: 0,
                synced_fingerprints: HashMap::new(),
            };
            g.backup_rules.push(rule);
            self.store.save_backup_rules(&g.backup_rules)?;
        }
        self.emit_snapshot();
        Ok(self.get_full_state())
    }

    pub fn update_backup_rule(&self, id: &str, patch: Value) -> anyhow::Result<Value> {
        {
            let mut g = self.inner.lock().unwrap();
            let Some(rule) = g.backup_rules.iter_mut().find(|r| r.id == id) else {
                anyhow::bail!("备份规则不存在");
            };
            if let Some(s) = patch.get("label").and_then(Value::as_str) {
                rule.label = s.trim().to_string();
            }
            if let Some(s) = patch.get("targetNodeId").and_then(Value::as_str) {
                rule.target_node_id = s.trim().to_string();
            }
            if let Some(v) = patch.get("targetFolderId") {
                rule.target_folder_id = v.as_str().map(ToOwned::to_owned);
            }
            if let Some(n) = patch.get("intervalMinutes").and_then(Value::as_u64) {
                rule.interval_minutes = n.clamp(5, 1440);
            }
            if let Some(b) = patch.get("enabled").and_then(Value::as_bool) {
                rule.enabled = b;
            }
            if let Some(b) = patch.get("ignoreHidden").and_then(Value::as_bool) {
                rule.ignore_hidden = b;
            }
            if let Some(n) = patch.get("maxFileSizeMb").and_then(Value::as_u64) {
                rule.max_file_size_mb = n;
            }
            self.store.save_backup_rules(&g.backup_rules)?;
        }
        self.emit_snapshot();
        Ok(self.get_full_state())
    }

    pub fn delete_backup_rule(&self, id: &str) -> anyhow::Result<Value> {
        {
            let mut g = self.inner.lock().unwrap();
            g.backup_rules.retain(|r| r.id != id);
            self.store.save_backup_rules(&g.backup_rules)?;
        }
        self.emit_snapshot();
        Ok(self.get_full_state())
    }

    pub fn scan_backup_rule(self: &Arc<Self>, id: &str, dry_run: bool) -> anyhow::Result<Value> {
        let rule = {
            let g = self.inner.lock().unwrap();
            g.backup_rules
                .iter()
                .find(|r| r.id == id)
                .cloned()
                .ok_or_else(|| anyhow::anyhow!("备份规则不存在"))?
        };
        let (all_files, skipped) = collect_files_recursive(&[rule.local_dir.clone()], 500);
        let max_bytes = rule.max_file_size_mb.saturating_mul(1024 * 1024);
        let mut pending_paths = Vec::new();
        let mut pending_bytes = 0u64;
        let mut unchanged = 0usize;
        let mut new_fps = rule.synced_fingerprints.clone();

        for (path, _) in &all_files {
            if rule.ignore_hidden {
                if let Some(name) = path.file_name().and_then(|n| n.to_str()) {
                    if name.starts_with('.') {
                        continue;
                    }
                }
            }
            let Ok(meta) = fs::metadata(path) else {
                continue;
            };
            let size = meta.len();
            if max_bytes > 0 && size > max_bytes {
                continue;
            }
            let mtime_ms = meta
                .modified()
                .ok()
                .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                .map(|d| d.as_millis() as u64)
                .unwrap_or(0);
            let key = path.to_string_lossy().to_string();
            if let Some(prev) = rule.synced_fingerprints.get(&key) {
                if prev.size == size && prev.mtime_ms == mtime_ms {
                    unchanged += 1;
                    continue;
                }
            }
            pending_bytes = pending_bytes.saturating_add(size);
            pending_paths.push(key.clone());
            new_fps.insert(key, FileFingerprint { size, mtime_ms });
        }

        let mut queued_count = 0usize;
        if !dry_run && !pending_paths.is_empty() && self.is_configured() {
            if let Ok(res) = self.start_uploads(json!({
                "filePaths": pending_paths,
                "targetNodeId": rule.target_node_id,
                "targetFolderId": rule.target_folder_id,
                "enableMicroBundles": true,
            })) {
                queued_count = res["queued"].as_u64().unwrap_or(0) as usize;
            }
            let mut g = self.inner.lock().unwrap();
            if let Some(r) = g.backup_rules.iter_mut().find(|r| r.id == id) {
                r.last_scan_at = Some(utc_iso_now());
                r.last_upload_count = queued_count;
                r.last_skipped_count = skipped;
                r.total_backed_up_count += queued_count;
                r.synced_fingerprints = new_fps;
            }
            let _ = self.store.save_backup_rules(&g.backup_rules);
        }

        let sample_files: Vec<String> = pending_paths.iter().take(10).cloned().collect();
        Ok(json!({
            "ruleId": id,
            "dryRun": dry_run,
            "pendingCount": pending_paths.len(),
            "pendingBytes": pending_bytes,
            "unchangedCount": unchanged,
            "skippedCount": skipped,
            "queuedCount": queued_count,
            "sampleFiles": sample_files,
            "state": self.get_full_state(),
        }))
    }

    pub fn get_local_preview_info(&self, content_hash: &str) -> Value {
        let mut g = self.inner.lock().unwrap();
        let found = g
            .history
            .iter()
            .find(|h| h.content_hash == content_hash && !h.saved_path.is_empty())
            .cloned();
        let Some(rec) = found else {
            return json!({ "available": false, "kind": "none", "reason": "not_local" });
        };
        let path = PathBuf::from(&rec.saved_path);
        let Ok(meta) = fs::metadata(&path) else {
            return json!({
                "available": false,
                "kind": "none",
                "reason": "missing_on_disk",
                "fileName": rec.file_name,
                "savedPath": rec.saved_path,
            });
        };
        if !meta.is_file() {
            return json!({ "available": false, "kind": "none", "reason": "missing_on_disk" });
        }
        let (kind, mime) = match classify_local_preview(&path) {
            ("unsupported", _) => classify_local_preview(Path::new(&rec.file_name)),
            other => other,
        };
        if kind == "unsupported" {
            return json!({
                "available": false,
                "kind": "unsupported",
                "reason": "unsupported_type",
                "fileName": rec.file_name,
                "mimeType": mime,
                "sizeBytes": meta.len(),
                "savedPath": rec.saved_path,
            });
        }
        if kind == "text" {
            let bytes = fs::read(&path).unwrap_or_default();
            let truncated = bytes.len() > 128 * 1024;
            let text = String::from_utf8_lossy(&bytes[..bytes.len().min(128 * 1024)]).to_string();
            return json!({
                "available": true,
                "kind": "text",
                "fileName": rec.file_name,
                "mimeType": mime,
                "sizeBytes": meta.len(),
                "savedPath": rec.saved_path,
                "textPreview": text,
                "truncated": truncated,
            });
        }

        let now = now_ms();
        g.preview_tokens.retain(|_, v| v.expires_at_ms > now);
        let token = random_hex(32);
        g.preview_tokens.insert(
            token.clone(),
            PreviewMediaGrant {
                file_path: path,
                mime_type: mime.to_string(),
                expires_at_ms: now + 15 * 60 * 1000,
            },
        );
        json!({
            "available": true,
            "kind": kind,
            "fileName": rec.file_name,
            "mimeType": mime,
            "sizeBytes": meta.len(),
            "savedPath": rec.saved_path,
            "mediaToken": token,
            "daemonPort": self.port,
        })
    }

    pub fn resolve_preview_media_token(&self, token: &str) -> Option<(PathBuf, String, u64)> {
        let mut g = self.inner.lock().unwrap();
        let entry = g.preview_tokens.get(token)?.clone();
        if entry.expires_at_ms <= now_ms() {
            g.preview_tokens.remove(token);
            return None;
        }
        let meta = fs::metadata(&entry.file_path).ok()?;
        if !meta.is_file() {
            return None;
        }
        Some((entry.file_path, entry.mime_type, meta.len()))
    }

    /// Spawn background 15s heartbeat loop (v1 plan polling is retired; relay-v2 fetches run on demand).
    pub fn spawn_background_loops(self: &Arc<Self>, cancel: CancellationToken) {
        let rt_hb = Arc::clone(self);
        tokio::spawn(async move {
            let mut ticker = tokio::time::interval(Duration::from_secs(15));
            loop {
                tokio::select! {
                    _ = cancel.cancelled() => break,
                    _ = ticker.tick() => {
                        if rt_hb.is_configured() {
                            let _ = rt_hb.send_heartbeat().await;
                        }
                    }
                }
            }
        });
    }
}

fn ensure_folder(folders: &mut Vec<DriveFolderEntry>, name: &str) -> String {
    if let Some(existing) = folders
        .iter()
        .find(|f| f.parent_id.is_none() && f.name == name)
    {
        return existing.id.clone();
    }
    let slug = hex::encode(Sha256::digest(format!("root:{name}").as_bytes()));
    let id = format!("fld_{}", &slug[..10]);
    folders.push(DriveFolderEntry {
        id: id.clone(),
        name: name.to_string(),
        parent_id: None,
        created_at: utc_iso_now(),
    });
    id
}

fn resolve_folder_chain(folders: &[DriveFolderEntry], folder_id: &str) -> Option<String> {
    let by_id: HashMap<&str, &DriveFolderEntry> = folders.iter().map(|f| (f.id.as_str(), f)).collect();
    let mut parts = Vec::new();
    let mut cur = Some(folder_id);
    let mut seen = HashSet::new();
    while let Some(id) = cur {
        if !seen.insert(id) || parts.len() >= 8 {
            break;
        }
        let Some(entry) = by_id.get(id) else {
            break;
        };
        parts.push(entry.name.clone());
        cur = entry.parent_id.as_deref();
    }
    if parts.is_empty() {
        return None;
    }
    parts.reverse();
    Some(parts.join("/"))
}
