//! Built-in Control-Plane inventory sync & 15s data-plane liveness heartbeat for `fognas-provider`.
//!
//! Replaces both Python `provider_sync.py` and `provider_runtime.py`:
//! - Emits `PUT /api/nodes/self/data-plane-status` with real 64-hex binary SHA-256
//! - Pushes catalog manifests to `POST /api/providers/{provider_id}/inventory` (falling back
//!   to `POST /api/files/manifests` on 404, matching `provider_sync.py` byte-for-byte)
//! - Carries all four `data_plane_*` generation fields so the control plane marks
//!   `provider_verified_up = True`

use std::collections::BTreeSet;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use fognas_proto::hash::DualHasher;
use fognas_proto::schema::DataPlaneStatusPayload;
use percent_encoding::{utf8_percent_encode, AsciiSet, NON_ALPHANUMERIC};
use serde::Serialize;
use tokio::sync::Notify;
use tokio_util::sync::CancellationToken;

use crate::catalog::FileCatalog;

pub const DEFAULT_PROTOCOLS: &str = "http_range";

/// Encode path segments while keeping safe URI characters and ':' (matching Python `quote(h, safe=":")`).
const HASH_ENCODE_SET: &AsciiSet = &NON_ALPHANUMERIC
    .remove(b':')
    .remove(b'-')
    .remove(b'_')
    .remove(b'.');

#[derive(Debug, Clone)]
pub struct ProviderSyncConfig {
    pub control_url: String,
    pub provider_id: String,
    pub node_token: String,
    pub endpoint_base: String,
    pub protocols: String,
    pub max_bandwidth_mbps: Option<f64>,
    pub control_ca_file: Option<PathBuf>,
    pub release_sha256: Option<String>,
    pub heartbeat_interval: Duration,
    pub inventory_interval: Duration,
    /// Python data-plane state directory; `provider-inventory.json` there lists the
    /// hashes last advertised so removed files are withdrawn even across restarts.
    pub state_root: Option<PathBuf>,
}

const INVENTORY_STATE_FILE: &str = "provider-inventory.json";

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct SyncSummary {
    pub synced: usize,
    pub manifests_created: usize,
    pub manifests_reused: usize,
    pub failed: usize,
}

#[derive(Debug, Serialize)]
struct ManifestCreatePayload<'a> {
    content_hash: &'a str,
    size_bytes: u64,
    file_name: &'a str,
    mime_type: &'a str,
    chunk_size: u64,
    chunk_hashes_json: String,
    created_by: &'a str,
    metadata_json: Option<String>,
}

#[derive(Debug, Serialize)]
struct InventoryUpsertPayload<'a> {
    content_hash: &'a str,
    available_chunks_json: Option<String>,
    protocols: &'a str,
    endpoint_hint: String,
    max_bandwidth_mbps: Option<f64>,
    current_load: f64,
    status: &'static str,
    expires_at: Option<String>,
    data_plane_sequence: u64,
    data_plane_release_sha256: &'a str,
    data_plane_process_id: u32,
    data_plane_process_started_at_unix: i64,
}

fn unix_now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

/// Naive-UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SS`), the shape Python `datetime.utcnow().isoformat()` sends.
fn iso_utc(unix: i64) -> String {
    let days = unix.div_euclid(86_400);
    let secs = unix.rem_euclid(86_400);
    // Howard Hinnant's civil_from_days
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + i64::from(month <= 2);
    format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}",
        secs / 3600,
        (secs % 3600) / 60,
        secs % 60
    )
}

fn is_inventory_hash(value: &str) -> bool {
    value.len() == 71
        && value.starts_with("sha256:")
        && value[7..].bytes().all(|b| b.is_ascii_hexdigit())
}

/// Mirror of Python `_load_hash_state`: unreadable, malformed or group/world-accessible
/// state is ignored rather than trusted.
fn load_hash_state(path: &Path) -> BTreeSet<String> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        match std::fs::metadata(path) {
            Ok(meta) if meta.permissions().mode() & 0o077 == 0 => {}
            _ => return BTreeSet::new(),
        }
    }
    let Ok(raw) = std::fs::read(path) else {
        return BTreeSet::new();
    };
    let Ok(serde_json::Value::Array(items)) = serde_json::from_slice::<serde_json::Value>(&raw) else {
        return BTreeSet::new();
    };
    items
        .into_iter()
        .filter_map(|v| v.as_str().map(str::to_owned))
        .filter(|v| is_inventory_hash(v))
        .collect()
}

fn store_hash_state(path: &Path, hashes: &BTreeSet<String>) -> std::io::Result<()> {
    use std::io::Write;
    let dir = path.parent().unwrap_or_else(|| Path::new("."));
    std::fs::create_dir_all(dir)?;
    let tmp = dir.join(format!(".{INVENTORY_STATE_FILE}.{}.tmp", std::process::id()));
    let mut body = serde_json::to_vec(&hashes.iter().collect::<Vec<_>>())?;
    body.push(b'\n');
    {
        let mut opts = std::fs::OpenOptions::new();
        opts.write(true).create(true).truncate(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            opts.mode(0o600);
        }
        let mut f = opts.open(&tmp)?;
        f.write_all(&body)?;
        f.sync_all()?;
    }
    std::fs::rename(&tmp, path)
}

/// Normalize control-plane base URL so API paths always anchor cleanly at `.../api`.
pub fn normalize_control_api_base(raw: &str) -> String {
    let trimmed = raw.trim().trim_end_matches('/');
    if trimmed.ends_with("/api") {
        trimmed.to_string()
    } else {
        format!("{trimmed}/api")
    }
}

/// Compute the real 64-char lowercase hex SHA-256 of the running executable.
pub fn current_binary_sha256() -> String {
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
    let hex_hash = h.finalize().sha256_hex;
    if hex_hash.len() == 64 && hex_hash.bytes().all(|b| b.is_ascii_hexdigit()) {
        hex_hash
    } else {
        "0".repeat(64)
    }
}

pub fn endpoint_for_content(endpoint_base: &str, content_hash: &str) -> String {
    let base = endpoint_base.trim().trim_end_matches('/');
    let quoted = utf8_percent_encode(content_hash, HASH_ENCODE_SET).to_string();
    format!("{base}/agent/files/{quoted}")
}

pub struct ProviderControlSync {
    http: reqwest::Client,
    api_base: String,
    config: ProviderSyncConfig,
    release_sha256: String,
    process_id: u32,
    process_started_at_unix: i64,
    sequence: AtomicU64,
    /// Highest heartbeat sequence the control plane acknowledged for this generation.
    /// Inventory declares only this one: an unacknowledged sequence is rejected
    /// (`provider_inventory_sequence_unacknowledged`).
    acked_sequence: AtomicU64,
    /// Hashes advertised by the last fully successful sync (used when no state_root).
    advertised: Mutex<Option<BTreeSet<String>>>,
}

impl ProviderControlSync {
    pub fn new(config: ProviderSyncConfig) -> anyhow::Result<Self> {
        let mut builder = reqwest::Client::builder()
            .no_proxy()
            .timeout(Duration::from_secs(20))
            .redirect(reqwest::redirect::Policy::none())
            .user_agent(format!("FogNAS-Provider-RS/{}", env!("CARGO_PKG_VERSION")));

        if let Some(ca_path) = &config.control_ca_file {
            let pem = std::fs::read(ca_path)?;
            for cert in reqwest::Certificate::from_pem_bundle(&pem)? {
                builder = builder.add_root_certificate(cert);
            }
        }

        let release_sha256 = config
            .release_sha256
            .as_deref()
            .map(str::trim)
            .filter(|s| s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit()))
            .map(|s| s.to_ascii_lowercase())
            .unwrap_or_else(current_binary_sha256);

        let api_base = normalize_control_api_base(&config.control_url);
        Ok(Self {
            http: builder.build()?,
            api_base,
            config,
            release_sha256,
            process_id: std::process::id(),
            process_started_at_unix: unix_now(),
            sequence: AtomicU64::new(0),
            acked_sequence: AtomicU64::new(0),
            advertised: Mutex::new(None),
        })
    }

    pub fn acknowledged_sequence(&self) -> u64 {
        self.acked_sequence.load(Ordering::Acquire)
    }

    pub fn release_sha256(&self) -> &str {
        &self.release_sha256
    }

    pub fn current_sequence(&self) -> u64 {
        self.sequence.load(Ordering::Acquire)
    }

    /// Emit `PUT /api/nodes/self/data-plane-status` heartbeat and return the new monotonic sequence.
    pub async fn send_heartbeat(&self) -> anyhow::Result<u64> {
        let seq = self.sequence.fetch_add(1, Ordering::AcqRel) + 1;
        let endpoint = self.config.endpoint_base.trim().trim_end_matches('/').to_string();
        let payload = DataPlaneStatusPayload {
            sequence: seq,
            release_sha256: self.release_sha256.clone(),
            process_id: self.process_id,
            process_started_at_unix: self.process_started_at_unix,
            observed_at_unix: unix_now(),
            modes: vec!["provider".into()],
            reported_up: true,
            provider_status: "healthy".into(),
            consumer_status: "disabled".into(),
            promotion_status: "disabled".into(),
            provider_endpoint: (!endpoint.is_empty()).then_some(endpoint),
        };

        let url = format!("{}/nodes/self/data-plane-status", self.api_base);
        let resp = self
            .http
            .put(&url)
            .header("X-Node-Token", &self.config.node_token)
            .header("Accept", "application/json")
            .json(&payload)
            .send()
            .await?;

        if !resp.status().is_success() {
            let status = resp.status();
            let text = resp.text().await.unwrap_or_default();
            anyhow::bail!("provider data-plane heartbeat failed ({status}): {text}");
        }
        // Same ACK check as the Python data plane: the response must echo this exact
        // process generation and sequence, otherwise nothing is authorised by it.
        let ack: serde_json::Value = resp.json().await?;
        let valid = ack.get("node_id").and_then(|v| v.as_str()) == Some(self.config.provider_id.as_str())
            && ack.get("sequence").and_then(|v| v.as_u64()) == Some(seq)
            && ack.get("release_sha256").and_then(|v| v.as_str()) == Some(self.release_sha256.as_str())
            && ack.get("process_id").and_then(|v| v.as_u64()) == Some(u64::from(self.process_id))
            && ack.get("process_started_at_unix").and_then(|v| v.as_i64())
                == Some(self.process_started_at_unix);
        if !valid {
            anyhow::bail!("control plane returned an invalid data-plane status ACK");
        }
        self.acked_sequence.fetch_max(seq, Ordering::AcqRel);
        Ok(seq)
    }

    /// Withdraw inventory rows for files no longer in the catalog (Python `_sync_inventory_unlocked`).
    async fn withdraw_removed(&self, current: BTreeSet<String>) -> anyhow::Result<usize> {
        let state_path = self.config.state_root.as_ref().map(|r| r.join(INVENTORY_STATE_FILE));
        let previous = match &state_path {
            Some(path) => load_hash_state(path),
            None => self.advertised.lock().unwrap().clone().unwrap_or_default(),
        };
        let encoded_provider = utf8_percent_encode(&self.config.provider_id, NON_ALPHANUMERIC).to_string();
        let mut withdrawn = 0;
        for content_hash in previous.difference(&current) {
            let encoded_hash = utf8_percent_encode(content_hash, HASH_ENCODE_SET).to_string();
            let url = format!("{}/providers/{encoded_provider}/inventory/{encoded_hash}", self.api_base);
            let resp = self
                .http
                .delete(&url)
                .header("X-Node-Token", &self.config.node_token)
                .header("Accept", "application/json")
                .send()
                .await?;
            if !resp.status().is_success() && resp.status() != reqwest::StatusCode::NOT_FOUND {
                anyhow::bail!("inventory withdrawal for {content_hash} failed: HTTP {}", resp.status());
            }
            withdrawn += 1;
        }
        match &state_path {
            Some(path) => store_hash_state(path, &current)?,
            None => *self.advertised.lock().unwrap() = Some(current),
        }
        Ok(withdrawn)
    }

    /// Sync all catalog manifests into the control plane, matching `provider_sync.py`.
    pub async fn sync_catalog_once(&self, catalog: &FileCatalog) -> anyhow::Result<SyncSummary> {
        // Inventory is authority-bearing: never publish before the control plane has
        // acknowledged this process generation (Python `_wait_for_status_authority`).
        if self.acknowledged_sequence() == 0 {
            self.send_heartbeat().await?;
        }
        let seq = self.acknowledged_sequence();
        if seq == 0 {
            anyhow::bail!("data-plane status not yet acknowledged by the control plane");
        }
        let expires_at = Some(iso_utc(
            unix_now() + 3 * self.config.inventory_interval.as_secs() as i64,
        ));

        let manifests = catalog.manifests(Some(&self.config.provider_id));
        if manifests.is_empty() {
            // Empty catalog: verify generation via POST /nodes/self/provider-verify so
            // upload-capable providers become schedulable even with zero local files.
            let verify_url = format!("{}/nodes/self/provider-verify", self.api_base);
            let verify_payload = serde_json::json!({
                "sequence": seq,
                "release_sha256": self.release_sha256,
                "process_id": self.process_id,
                "process_started_at_unix": self.process_started_at_unix,
            });
            let resp = self
                .http
                .post(&verify_url)
                .header("X-Node-Token", &self.config.node_token)
                .header("Accept", "application/json")
                .json(&verify_payload)
                .send()
                .await;
            if let Ok(r) = resp {
                if !r.status().is_success() && r.status() != reqwest::StatusCode::NOT_FOUND {
                    tracing::warn!(status = %r.status(), "provider-verify empty catalog rejected");
                }
            }
            self.withdraw_removed(BTreeSet::new()).await?;
            return Ok(SyncSummary::default());
        }
        let encoded_provider = utf8_percent_encode(&self.config.provider_id, NON_ALPHANUMERIC).to_string();
        let inventory_url = format!("{}/providers/{encoded_provider}/inventory", self.api_base);
        let manifests_url = format!("{}/files/manifests", self.api_base);

        let mut summary = SyncSummary::default();

        for manifest in &manifests {
            let endpoint_hint =
                endpoint_for_content(&self.config.endpoint_base, &manifest.content_hash);
            let inv_payload = InventoryUpsertPayload {
                content_hash: &manifest.content_hash,
                available_chunks_json: None,
                protocols: &self.config.protocols,
                endpoint_hint,
                max_bandwidth_mbps: self.config.max_bandwidth_mbps,
                current_load: 0.0,
                status: "available",
                expires_at: expires_at.clone(),
                data_plane_sequence: seq,
                data_plane_release_sha256: &self.release_sha256,
                data_plane_process_id: self.process_id,
                data_plane_process_started_at_unix: self.process_started_at_unix,
            };

            let resp = self
                .http
                .post(&inventory_url)
                .header("X-Node-Token", &self.config.node_token)
                .header("Accept", "application/json")
                .json(&inv_payload)
                .send()
                .await;

            let resp = match resp {
                Ok(r) => r,
                Err(err) => {
                    tracing::warn!(
                        content_hash = %manifest.content_hash,
                        error = %err,
                        "inventory sync network error"
                    );
                    summary.failed += 1;
                    continue;
                }
            };

            if resp.status().is_success() {
                summary.synced += 1;
                summary.manifests_reused += 1;
                continue;
            }

            if resp.status() == reqwest::StatusCode::NOT_FOUND {
                // First provider for this content hash: create canonical manifest, then retry inventory.
                let chunk_hashes_json =
                    serde_json::to_string(&manifest.chunk_hashes).unwrap_or_else(|_| "[]".into());
                let manifest_payload = ManifestCreatePayload {
                    content_hash: &manifest.content_hash,
                    size_bytes: manifest.size_bytes,
                    file_name: &manifest.file_name,
                    mime_type: &manifest.mime_type,
                    chunk_size: manifest.chunk_size,
                    chunk_hashes_json,
                    created_by: manifest
                        .created_by
                        .as_deref()
                        .unwrap_or(&self.config.provider_id),
                    metadata_json: None,
                };

                let create_resp = self
                    .http
                    .post(&manifests_url)
                    .header("X-Node-Token", &self.config.node_token)
                    .header("Accept", "application/json")
                    .json(&manifest_payload)
                    .send()
                    .await;

                let created_ok = match create_resp {
                    Ok(r) if r.status().is_success() => {
                        summary.manifests_created += 1;
                        true
                    }
                    Ok(r) if r.status() == reqwest::StatusCode::FORBIDDEN => {
                        // Another provider won the create race; proceed to retry inventory.
                        summary.manifests_reused += 1;
                        true
                    }
                    Ok(r) => {
                        tracing::warn!(
                            content_hash = %manifest.content_hash,
                            status = %r.status(),
                            "manifest creation rejected"
                        );
                        false
                    }
                    Err(err) => {
                        tracing::warn!(
                            content_hash = %manifest.content_hash,
                            error = %err,
                            "manifest creation request error"
                        );
                        false
                    }
                };

                if !created_ok {
                    summary.failed += 1;
                    continue;
                }

                let retry_resp = self
                    .http
                    .post(&inventory_url)
                    .header("X-Node-Token", &self.config.node_token)
                    .header("Accept", "application/json")
                    .json(&inv_payload)
                    .send()
                    .await;

                match retry_resp {
                    Ok(r) if r.status().is_success() => {
                        summary.synced += 1;
                    }
                    Ok(r) => {
                        tracing::warn!(
                            content_hash = %manifest.content_hash,
                            status = %r.status(),
                            "inventory retry failed after manifest creation"
                        );
                        summary.failed += 1;
                    }
                    Err(err) => {
                        tracing::warn!(
                            content_hash = %manifest.content_hash,
                            error = %err,
                            "inventory retry network error"
                        );
                        summary.failed += 1;
                    }
                }
            } else {
                tracing::warn!(
                    content_hash = %manifest.content_hash,
                    status = %resp.status(),
                    "inventory upsert failed"
                );
                summary.failed += 1;
            }
        }

        // Like Python, only a fully successful pass may withdraw rows or move the
        // advertised-state baseline; a partial failure retries everything next time.
        if summary.failed == 0 {
            let current = manifests.iter().map(|m| m.content_hash.clone()).collect();
            self.withdraw_removed(current).await?;
        }
        Ok(summary)
    }

    /// Run continuous heartbeat + periodic & event-driven inventory sync until cancelled.
    pub async fn run_background(
        self: Arc<Self>,
        catalog: Arc<FileCatalog>,
        notify: Arc<Notify>,
        cancel: CancellationToken,
    ) {
        if let Err(err) = self.send_heartbeat().await {
            tracing::warn!(error = %err, "initial provider data-plane heartbeat failed");
        }
        if let Err(err) = self.sync_catalog_once(&catalog).await {
            tracing::warn!(error = %err, "initial provider inventory sync failed");
        }

        let mut hb_interval =
            tokio::time::interval(self.config.heartbeat_interval.max(Duration::from_secs(5)));
        let mut inv_interval =
            tokio::time::interval(self.config.inventory_interval.max(Duration::from_secs(10)));
        // Consume immediate first ticks (we already ran initial sync above).
        hb_interval.tick().await;
        inv_interval.tick().await;

        loop {
            tokio::select! {
                _ = cancel.cancelled() => {
                    tracing::info!("provider control-plane sync loop shutting down");
                    break;
                }
                _ = hb_interval.tick() => {
                    if let Err(err) = self.send_heartbeat().await {
                        tracing::warn!(error = %err, "provider data-plane heartbeat failed");
                    }
                }
                _ = inv_interval.tick() => {
                    match self.sync_catalog_once(&catalog).await {
                        Ok(s) if s.synced > 0 || s.failed > 0 => {
                            tracing::debug!(
                                synced = s.synced,
                                created = s.manifests_created,
                                reused = s.manifests_reused,
                                failed = s.failed,
                                "periodic provider inventory sync"
                            );
                        }
                        Err(err) => tracing::warn!(error = %err, "periodic provider inventory sync failed"),
                        _ => {}
                    }
                }
                _ = notify.notified() => {
                    match self.sync_catalog_once(&catalog).await {
                        Ok(s) => {
                            tracing::info!(
                                synced = s.synced,
                                created = s.manifests_created,
                                failed = s.failed,
                                "event-triggered provider inventory sync after replica assemble"
                            );
                        }
                        Err(err) => tracing::warn!(error = %err, "event-triggered inventory sync failed"),
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::extract::{Path as AxumPath, State};
    use axum::http::{HeaderMap, StatusCode};
    use axum::routing::{delete, post, put};
    use axum::{Json, Router};
    use std::collections::HashSet;
    use std::sync::Mutex;

    #[derive(Default)]
    struct MockCpState {
        heartbeats: Mutex<Vec<DataPlaneStatusPayload>>,
        known_manifests: Mutex<HashSet<String>>,
        manifest_creates: Mutex<Vec<serde_json::Value>>,
        inventory_calls: Mutex<Vec<serde_json::Value>>,
        withdrawals: Mutex<Vec<String>>,
        reject_ack: std::sync::atomic::AtomicBool,
    }

    #[tokio::test]
    async fn provider_heartbeat_and_inventory_sync_404_fallback_and_reuse() {
        let tmp = tempfile::tempdir().unwrap();
        let file_path = tmp.path().join("demo.bin");
        std::fs::write(&file_path, vec![0xABu8; 64 * 1024]).unwrap();

        let catalog = Arc::new(FileCatalog::new(tmp.path().to_path_buf()).unwrap());
        catalog.refresh();
        assert_eq!(catalog.len(), 1);

        let cp_state = Arc::new(MockCpState::default());
        let app = Router::new()
            .route(
                "/api/nodes/self/data-plane-status",
                put(
                    |State(st): State<Arc<MockCpState>>,
                     headers: HeaderMap,
                     Json(body): Json<DataPlaneStatusPayload>| async move {
                        assert_eq!(
                            headers.get("x-node-token").and_then(|v| v.to_str().ok()),
                            Some("tok-provider-test")
                        );
                        assert_eq!(body.release_sha256.len(), 64);
                        assert!(body.release_sha256.bytes().all(|b| b.is_ascii_hexdigit()));
                        assert_eq!(body.modes, vec!["provider".to_string()]);
                        assert_eq!(
                            body.provider_endpoint.as_deref(),
                            Some("https://edge1.fogidc.com:9090")
                        );
                        let bad = st.reject_ack.load(std::sync::atomic::Ordering::SeqCst);
                        let ack = serde_json::json!({
                            "node_id": "fs-jp-edge-1",
                            // A wrong echo must not count as an acknowledgement
                            "sequence": if bad { body.sequence + 100 } else { body.sequence },
                            "release_sha256": body.release_sha256,
                            "process_id": body.process_id,
                            "process_started_at_unix": body.process_started_at_unix,
                        });
                        st.heartbeats.lock().unwrap().push(body);
                        Json(ack)
                    },
                ),
            )
            .route(
                "/api/providers/:provider_id/inventory",
                post(
                    |State(st): State<Arc<MockCpState>>,
                     AxumPath(pid): AxumPath<String>,
                     Json(body): Json<serde_json::Value>| async move {
                        assert_eq!(pid, "fs-jp-edge-1");
                        let ch = body["content_hash"].as_str().unwrap().to_string();
                        if !st.known_manifests.lock().unwrap().contains(&ch) {
                            return (
                                StatusCode::NOT_FOUND,
                                Json(serde_json::json!({ "detail": "manifest not found" })),
                            );
                        }
                        st.inventory_calls.lock().unwrap().push(body);
                        (StatusCode::OK, Json(serde_json::json!({ "ok": true })))
                    },
                ),
            )
            .route(
                "/api/providers/:provider_id/inventory/:content_hash",
                delete(
                    |State(st): State<Arc<MockCpState>>,
                     AxumPath((pid, ch)): AxumPath<(String, String)>| async move {
                        assert_eq!(pid, "fs-jp-edge-1");
                        st.withdrawals.lock().unwrap().push(ch);
                        StatusCode::NO_CONTENT
                    },
                ),
            )
            .route(
                "/api/files/manifests",
                post(
                    |State(st): State<Arc<MockCpState>>,
                     Json(body): Json<serde_json::Value>| async move {
                        let ch = body["content_hash"].as_str().unwrap().to_string();
                        st.known_manifests.lock().unwrap().insert(ch);
                        st.manifest_creates.lock().unwrap().push(body);
                        (StatusCode::CREATED, Json(serde_json::json!({ "ok": true })))
                    },
                ),
            )
            .with_state(Arc::clone(&cp_state));

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(listener, app).await.unwrap();
        });

        let state_dir = tempfile::tempdir().unwrap();
        let sync = ProviderControlSync::new(ProviderSyncConfig {
            control_url: format!("http://{addr}"),
            provider_id: "fs-jp-edge-1".into(),
            node_token: "tok-provider-test".into(),
            endpoint_base: "https://edge1.fogidc.com:9090".into(),
            protocols: DEFAULT_PROTOCOLS.into(),
            max_bandwidth_mbps: Some(500.0),
            control_ca_file: None,
            release_sha256: None,
            heartbeat_interval: Duration::from_secs(15),
            inventory_interval: Duration::from_secs(30),
            state_root: Some(state_dir.path().to_path_buf()),
        })
        .unwrap();

        // An ACK that does not echo this generation/sequence authorises nothing
        cp_state.reject_ack.store(true, std::sync::atomic::Ordering::SeqCst);
        assert!(sync.sync_catalog_once(&catalog).await.is_err());
        assert_eq!(sync.acknowledged_sequence(), 0);
        assert!(cp_state.inventory_calls.lock().unwrap().is_empty());
        cp_state.reject_ack.store(false, std::sync::atomic::Ordering::SeqCst);

        // First accepted sync: heartbeat seq=2 (seq=1 was the rejected ACK), hits 404 ->
        // creates manifest -> retries inventory
        let s1 = sync.sync_catalog_once(&catalog).await.unwrap();
        assert_eq!(
            s1,
            SyncSummary {
                synced: 1,
                manifests_created: 1,
                manifests_reused: 0,
                failed: 0,
            }
        );
        assert_eq!(cp_state.heartbeats.lock().unwrap().len(), 2);
        assert_eq!(cp_state.manifest_creates.lock().unwrap().len(), 1);

        let inv0 = cp_state.inventory_calls.lock().unwrap()[0].clone();
        // seq 1 was the rejected ACK; inventory declares the acknowledged seq 2
        assert_eq!(inv0["data_plane_sequence"], 2);
        let expires = inv0["expires_at"].as_str().unwrap();
        assert_eq!(expires.len(), 19);
        assert!(expires.starts_with("20") && &expires[10..11] == "T");
        assert_eq!(inv0["data_plane_release_sha256"], sync.release_sha256());
        assert_eq!(inv0["data_plane_process_id"], std::process::id());
        assert!(inv0["endpoint_hint"]
            .as_str()
            .unwrap()
            .starts_with("https://edge1.fogidc.com:9090/agent/files/sha256:"));

        // Second sync: reuses existing manifest without creating again!
        let seq3 = sync.send_heartbeat().await.unwrap();
        assert_eq!(seq3, 3);
        let s2 = sync.sync_catalog_once(&catalog).await.unwrap();
        assert_eq!(
            s2,
            SyncSummary {
                synced: 1,
                manifests_created: 0,
                manifests_reused: 1,
                failed: 0,
            }
        );
        assert_eq!(cp_state.manifest_creates.lock().unwrap().len(), 1);
        assert_eq!(cp_state.inventory_calls.lock().unwrap().len(), 2);
        assert_eq!(cp_state.inventory_calls.lock().unwrap()[1]["data_plane_sequence"], 3);
        assert!(cp_state.withdrawals.lock().unwrap().is_empty());

        // Deleting the file withdraws its inventory row, and the baseline persists
        let advertised = inv0["content_hash"].as_str().unwrap().to_string();
        std::fs::remove_file(&file_path).unwrap();
        catalog.refresh();
        sync.sync_catalog_once(&catalog).await.unwrap();
        assert_eq!(*cp_state.withdrawals.lock().unwrap(), vec![advertised]);
        let state = std::fs::read_to_string(state_dir.path().join("provider-inventory.json")).unwrap();
        assert_eq!(state.trim(), "[]");
        sync.sync_catalog_once(&catalog).await.unwrap();
        assert_eq!(cp_state.withdrawals.lock().unwrap().len(), 1);
    }

    #[test]
    fn iso_utc_matches_python_naive_isoformat() {
        assert_eq!(iso_utc(0), "1970-01-01T00:00:00");
        assert_eq!(iso_utc(1_800_000_000), "2027-01-15T08:00:00");
        assert_eq!(iso_utc(951_782_400), "2000-02-29T00:00:00");
    }
}
