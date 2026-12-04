//! Control-plane HTTP client & NodeAgent lifecycle (enrollment, heartbeats, capability sync).

use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use percent_encoding::{utf8_percent_encode, NON_ALPHANUMERIC};
use rand::Rng;
use serde_json::{json, Map, Value};
use tokio_util::sync::CancellationToken;

use crate::config::{AgentConfig, AgentError, AgentState, StateStore};
use crate::metrics::{capability_records, collect_inventory, epoch_to_iso8601, InventorySnapshot};
use crate::AGENT_VERSION;

pub struct ControlPlaneClient {
    http: reqwest::Client,
    endpoint: String,
}

impl ControlPlaneClient {
    pub fn new(config: &AgentConfig) -> Result<Self, AgentError> {
        let mut builder = reqwest::Client::builder()
            .timeout(Duration::from_secs_f64(config.request_timeout_seconds))
            .redirect(reqwest::redirect::Policy::none())
            .user_agent(format!("VPSAggregation-Agent/{AGENT_VERSION}"));

        if let Some(ca_path) = &config.ca_file {
            let pem = std::fs::read(ca_path)?;
            for cert in reqwest::Certificate::from_pem_bundle(&pem)
                .map_err(|e| AgentError::Config(format!("invalid CA bundle: {e}")))?
            {
                builder = builder.add_root_certificate(cert);
            }
        }
        if !config.verify_tls && config.allow_insecure_transport {
            builder = builder.danger_accept_invalid_certs(true);
        }

        let http = builder
            .build()
            .map_err(|e| AgentError::Config(format!("failed to build HTTP client: {e}")))?;

        Ok(Self {
            http,
            endpoint: config.endpoint.trim_end_matches('/').to_string(),
        })
    }

    async fn request_json(
        &self,
        method: reqwest::Method,
        path: &str,
        payload: Option<&Value>,
        auth_header: (&str, &str),
    ) -> Result<Value, AgentError> {
        let url = format!("{}{}", self.endpoint, path);
        let mut req = self
            .http
            .request(method, &url)
            .header("Accept", "application/json")
            .header(auth_header.0, auth_header.1);
        if let Some(body) = payload {
            req = req.json(body);
        }
        let resp = req
            .send()
            .await
            .map_err(|e| AgentError::Network(e.to_string()))?;
        let status = resp.status();
        let text = resp.text().await.unwrap_or_default();
        if !status.is_success() {
            let detail = serde_json::from_str::<Value>(&text)
                .ok()
                .and_then(|v| v.get("detail").and_then(Value::as_str).map(ToOwned::to_owned))
                .unwrap_or_else(|| {
                    if text.is_empty() {
                        "request rejected".into()
                    } else {
                        text.chars().take(300).collect()
                    }
                });
            return Err(AgentError::ControlPlane {
                status: status.as_u16(),
                detail,
            });
        }
        if text.trim().is_empty() {
            return Ok(json!({}));
        }
        serde_json::from_str(&text)
            .map_err(|e| AgentError::Config(format!("control plane returned invalid JSON: {e}")))
    }

    pub async fn enroll(
        &self,
        payload: &Value,
        enrollment_key: &str,
    ) -> Result<Value, AgentError> {
        self.request_json(
            reqwest::Method::POST,
            "/nodes/",
            Some(payload),
            ("X-API-Key", enrollment_key),
        )
        .await
    }

    pub async fn heartbeat(
        &self,
        payload: &Value,
        node_token: &str,
    ) -> Result<(Value, f64), AgentError> {
        let started = Instant::now();
        let resp = self
            .request_json(
                reqwest::Method::POST,
                "/nodes/heartbeat",
                Some(payload),
                ("X-Node-Token", node_token),
            )
            .await?;
        let elapsed_ms = started.elapsed().as_secs_f64() * 1000.0;
        Ok((resp, elapsed_ms))
    }

    pub async fn upsert_capability(
        &self,
        node_id: &str,
        cap_type: &str,
        cap_key: &str,
        payload: &Value,
        node_token: &str,
    ) -> Result<Value, AgentError> {
        let q_node = utf8_percent_encode(node_id, NON_ALPHANUMERIC);
        let q_key = utf8_percent_encode(cap_key, NON_ALPHANUMERIC);
        let path = format!("/nodes/{q_node}/capabilities/{cap_type}/{q_key}");
        self.request_json(
            reqwest::Method::PUT,
            &path,
            Some(payload),
            ("X-Node-Token", node_token),
        )
        .await
    }

    pub async fn report_install_result(
        &self,
        status: &str,
        scheduler: &str,
        message: &str,
        node_token: &str,
    ) -> Result<Value, AgentError> {
        let body = json!({
            "status": status,
            "scheduler": if scheduler.is_empty() { Value::Null } else { json!(scheduler) },
            "message": if message.is_empty() { Value::Null } else { json!(message) },
        });
        self.request_json(
            reqwest::Method::POST,
            "/nodes/install-result",
            Some(&body),
            ("X-Node-Token", node_token),
        )
        .await
    }
}

pub struct NodeAgent {
    config: AgentConfig,
    client: ControlPlaneClient,
    store: StateStore,
    state: AgentState,
    last_capability_sync: Option<Instant>,
}

impl NodeAgent {
    pub fn new(config: AgentConfig) -> Result<Self, AgentError> {
        let client = ControlPlaneClient::new(&config)?;
        let store = StateStore::new(config.state_path.clone());
        let state = store.load()?;
        Ok(Self {
            config,
            client,
            store,
            state,
            last_capability_sync: None,
        })
    }

    pub fn node_token(&self) -> String {
        if !self.config.node_token.is_empty() {
            self.config.node_token.clone()
        } else {
            self.state.node_token.clone()
        }
    }

    pub fn node_id(&self) -> String {
        if !self.config.node_id.is_empty() {
            self.config.node_id.clone()
        } else {
            self.state.node_id.clone()
        }
    }

    pub async fn ensure_enrolled(&mut self, heartbeat: &Map<String, Value>) -> Result<(), AgentError> {
        if !self.node_token().is_empty() {
            return Ok(());
        }
        if self.config.enrollment_key.is_empty() {
            return Err(AgentError::Config(
                "node token is missing and no enrollment key was configured".into(),
            ));
        }
        let mut payload = Map::new();
        payload.insert("name".into(), json!(self.config.node_name));
        if let Some(r) = heartbeat.get("roles") {
            payload.insert("roles".into(), r.clone());
        }
        if let Some(c) = heartbeat.get("capabilities") {
            payload.insert("capabilities".into(), c.clone());
        }
        if !self.config.node_id.is_empty() {
            payload.insert("node_id".into(), json!(self.config.node_id));
        }
        if !self.config.region.is_empty() {
            payload.insert("region".into(), json!(self.config.region));
        }
        if !self.config.ip_address.is_empty() {
            payload.insert("ip_address".into(), json!(self.config.ip_address));
        }
        for key in [
            "cpu_cores",
            "cpu_name",
            "memory_total_mb",
            "disk_total_gb",
            "os_name",
            "kernel_version",
            "architecture",
            "virtualization",
            "agent_version",
        ] {
            if let Some(v) = heartbeat.get(key) {
                payload.insert(key.into(), v.clone());
            }
        }

        let resp = self
            .client
            .enroll(&Value::Object(payload), &self.config.enrollment_key)
            .await?;
        let token = resp
            .get("access_token")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        let nid = resp
            .get("node_id")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        if token.is_empty() || nid.is_empty() {
            return Err(AgentError::Config(
                "enrollment response did not include node_id and access_token".into(),
            ));
        }
        let now_s = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0);
        self.state.node_id = nid.clone();
        self.state.node_token = token;
        self.state.enrolled_at = Some(epoch_to_iso8601(now_s));
        self.store.save(&self.state)?;
        tracing::info!(node_id = %nid, "node enrolled and active");
        Ok(())
    }

    pub async fn report_install_result(
        &self,
        status: &str,
        scheduler: &str,
        message: &str,
    ) -> Result<Value, AgentError> {
        let tok = self.node_token();
        if tok.is_empty() {
            return Err(AgentError::Config(
                "node token is required to report install result".into(),
            ));
        }
        self.client
            .report_install_result(status, scheduler, message, &tok)
            .await
    }

    async fn sync_capabilities(
        &mut self,
        heartbeat: &Map<String, Value>,
        inventory: &InventorySnapshot,
        force: bool,
    ) {
        let due = force
            || self.last_capability_sync.is_none()
            || self
                .last_capability_sync
                .map(|t| t.elapsed().as_secs_f64() >= self.config.capability_sync_seconds)
                .unwrap_or(true);
        if !due {
            return;
        }
        let nid = self.node_id();
        let tok = self.node_token();
        if nid.is_empty() || tok.is_empty() {
            return;
        }
        for (cap_type, cap_key, payload) in capability_records(heartbeat, inventory) {
            if let Err(err) = self
                .client
                .upsert_capability(&nid, &cap_type, &cap_key, &payload, &tok)
                .await
            {
                match err {
                    AgentError::ControlPlane { status: 404 | 405, .. } => {
                        tracing::debug!("structured capability API unavailable");
                        break;
                    }
                    other => {
                        tracing::warn!(
                            cap_type,
                            cap_key,
                            error = %other,
                            "capability sync failed"
                        );
                    }
                }
            }
        }
        self.last_capability_sync = Some(Instant::now());
    }

    pub async fn run_once(&mut self, force_capability_sync: bool) -> Result<Value, AgentError> {
        let cfg = self.config.clone();
        let (mut heartbeat, inventory) =
            tokio::task::spawn_blocking(move || collect_inventory(&cfg))
                .await
                .map_err(|e| AgentError::Config(format!("metrics task failed: {e}")))?;

        self.ensure_enrolled(&heartbeat).await?;

        if let Some(prev_rtt) = self.state.last_rtt_ms {
            heartbeat.insert("rtt_ms".into(), json!((prev_rtt * 100.0).round() / 100.0));
        }

        let now_secs_f = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0);

        if inventory.nominal_bandwidth_mbps > 0.0 {
            if let (Some(prev_bytes), Some(prev_ts)) =
                (self.state.last_net_bytes, self.state.last_net_ts)
            {
                let dt = now_secs_f - prev_ts;
                if dt >= 1.0 && inventory.net_bytes_total >= prev_bytes {
                    let used_mbps = ((inventory.net_bytes_total - prev_bytes) as f64 * 8.0)
                        / (dt * 1_000_000.0);
                    let free_mbps =
                        ((inventory.nominal_bandwidth_mbps - used_mbps).max(1.0) * 10.0).round()
                            / 10.0;
                    heartbeat.insert("free_bandwidth_mbps".into(), json!(free_mbps));
                }
            }
        }

        let tok = self.node_token();
        let (resp, elapsed_ms) = self
            .client
            .heartbeat(&Value::Object(heartbeat.clone()), &tok)
            .await?;

        let resolved_node_id = resp
            .get("node_id")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| self.node_id());

        self.state.node_id = resolved_node_id;
        self.state.node_token = tok;
        self.state.last_rtt_ms = Some((elapsed_ms * 100.0).round() / 100.0);
        self.state.last_net_bytes = Some(inventory.net_bytes_total);
        self.state.last_net_ts = Some(now_secs_f);
        self.state.last_heartbeat_at = Some(epoch_to_iso8601(now_secs_f as u64));
        self.store.save(&self.state)?;

        self.sync_capabilities(&heartbeat, &inventory, force_capability_sync)
            .await;

        Ok(resp)
    }

    pub async fn run_forever(&mut self, cancel: CancellationToken) {
        let mut failures: u32 = 0;
        loop {
            if cancel.is_cancelled() {
                break;
            }
            let delay_secs = match self.run_once(false).await {
                Ok(resp) => {
                    failures = 0;
                    let nid = resp
                        .get("node_id")
                        .and_then(Value::as_str)
                        .unwrap_or(&self.state.node_id);
                    let status = resp
                        .get("status")
                        .and_then(Value::as_str)
                        .unwrap_or("active");
                    tracing::info!(node_id = nid, status, "heartbeat accepted");
                    self.config.interval_seconds
                }
                Err(err) => {
                    failures = failures.saturating_add(1);
                    let exp = (1u32 << failures.min(5)) as f64;
                    let max_delay = (self.config.interval_seconds * exp).min(300.0);
                    let jitter: f64 = rand::thread_rng().gen_range(0.75..=1.0);
                    let d = (max_delay * jitter).max(self.config.interval_seconds);
                    tracing::error!(error = %err, retry_secs = d, "heartbeat failed");
                    d
                }
            };

            tokio::select! {
                _ = cancel.cancelled() => break,
                _ = tokio::time::sleep(Duration::from_secs_f64(delay_secs)) => {}
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::extract::{Path as AxumPath, State};
    use axum::http::HeaderMap;
    use axum::routing::{post, put};
    use axum::{Json, Router};
    use std::sync::{Arc, Mutex};

    #[derive(Default)]
    struct MockAgentCp {
        enrolled: Mutex<Vec<Value>>,
        heartbeats: Mutex<Vec<Value>>,
        capabilities: Mutex<Vec<(String, String, String, Value)>>,
    }

    #[tokio::test]
    async fn agent_enrolls_persists_token_sends_heartbeat_and_multi_volume_capabilities() {
        let tmp = tempfile::tempdir().unwrap();
        let v1 = tmp.path().join("vol1");
        let v2 = tmp.path().join("vol2");
        std::fs::create_dir_all(&v1).unwrap();
        std::fs::create_dir_all(&v2).unwrap();

        let cp_state = Arc::new(MockAgentCp::default());
        let app = Router::new()
            .route(
                "/api/nodes/",
                post(
                    |State(st): State<Arc<MockAgentCp>>,
                     headers: HeaderMap,
                     Json(body): Json<Value>| async move {
                        assert_eq!(
                            headers.get("x-api-key").and_then(|v| v.to_str().ok()),
                            Some("enroll-secret-key")
                        );
                        st.enrolled.lock().unwrap().push(body);
                        Json(json!({
                            "node_id": "fs-cn-synology-sa6400",
                            "access_token": "issued-node-token-xyz",
                            "status": "active"
                        }))
                    },
                ),
            )
            .route(
                "/api/nodes/heartbeat",
                post(
                    |State(st): State<Arc<MockAgentCp>>,
                     headers: HeaderMap,
                     Json(body): Json<Value>| async move {
                        assert_eq!(
                            headers.get("x-node-token").and_then(|v| v.to_str().ok()),
                            Some("issued-node-token-xyz")
                        );
                        st.heartbeats.lock().unwrap().push(body);
                        Json(json!({
                            "node_id": "fs-cn-synology-sa6400",
                            "status": "active"
                        }))
                    },
                ),
            )
            .route(
                "/api/nodes/:node_id/capabilities/:cap_type/:cap_key",
                put(
                    |State(st): State<Arc<MockAgentCp>>,
                     AxumPath((nid, ctype, ckey)): AxumPath<(String, String, String)>,
                     headers: HeaderMap,
                     Json(body): Json<Value>| async move {
                        assert_eq!(
                            headers.get("x-node-token").and_then(|v| v.to_str().ok()),
                            Some("issued-node-token-xyz")
                        );
                        st.capabilities
                            .lock()
                            .unwrap()
                            .push((nid, ctype, ckey, body));
                        Json(json!({ "ok": true }))
                    },
                ),
            )
            .with_state(Arc::clone(&cp_state));

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(listener, app).await.unwrap();
        });

        let state_path = tmp.path().join("state.json");
        let cfg = AgentConfig {
            endpoint: format!("http://{addr}/api"),
            node_token: String::new(),
            enrollment_key: "enroll-secret-key".into(),
            node_id: "fs-cn-synology-sa6400".into(),
            node_name: "sa6400-test".into(),
            region: "CN".into(),
            ip_address: String::new(),
            interval_seconds: 15.0,
            request_timeout_seconds: 10.0,
            capability_sync_seconds: 60.0,
            roles: vec!["nas".into(), "storage".into()],
            capabilities: vec![],
            state_path: state_path.clone(),
            disk_path: v1.clone(),
            disk_paths: vec![("volume1".into(), v1), ("volume2".into(), v2)],
            ca_file: None,
            verify_tls: true,
            allow_insecure_transport: false,
            tailscale_command: String::new(),
            nominal_bandwidth_mbps: 1000.0,
        };

        let mut agent = NodeAgent::new(cfg).unwrap();
        let resp = agent.run_once(true).await.unwrap();
        assert_eq!(resp["status"], "active");

        // Verify enrollment happened once & persisted state.json
        assert_eq!(cp_state.enrolled.lock().unwrap().len(), 1);
        assert_eq!(cp_state.heartbeats.lock().unwrap().len(), 1);
        let persisted = StateStore::new(state_path).load().unwrap();
        assert_eq!(persisted.node_token, "issued-node-token-xyz");

        // Verify both storage volumes were synced as structured capabilities!
        let caps = cp_state.capabilities.lock().unwrap();
        assert!(caps
            .iter()
            .any(|(nid, t, k, _)| nid == "fs-cn-synology-sa6400" && t == "storage" && k == "volume1"));
        assert!(caps
            .iter()
            .any(|(nid, t, k, _)| nid == "fs-cn-synology-sa6400" && t == "storage" && k == "volume2"));
    }
}
