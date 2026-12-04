//! Pooled Keep-Alive HTTP/2 + rustls Control-Plane API client.

use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

use fognas_proto::schema::{
    ChunkProgressBatchRequest, ChunkProgressItem, ClientCommandItem, ClientCommandResultRequest,
    ClientRelayActionRequest, ClientRelayActionResponse, ClientTransferCreateRequest,
    DataPlaneStatusPayload, DownloadPlan, RelayV2ChunksReadyRequest, RelayV2ChunksReadyResponse,
    RelayV2CompleteRequest, RelayV2FetchJob, RelayV2FetchStatus, RelayV2InitResponse,
    RelayV2LandingAuditPage, RelayV2LandingMissing, RelayV2PendingSession, TransferReportPayload,
};
use percent_encoding::{utf8_percent_encode, NON_ALPHANUMERIC};
use reqwest::{Certificate, Client, StatusCode};

pub const USER_AGENT: &str = "FogNAS-Rust-DataPlane/0.2.0";

pub struct ControlClient {
    api_base: String,
    node_token: String,
    http: Client,
    batch_progress_supported: AtomicBool,
    use_legacy_relay_v2_prefix: AtomicBool,
    v1_plans_supported: AtomicBool,
}

impl ControlClient {
    pub fn new(
        control_url: &str,
        node_token: &str,
        ca_file: Option<&Path>,
        timeout: Duration,
    ) -> anyhow::Result<Self> {
        let mut builder = Client::builder()
            .user_agent(USER_AGENT)
            .timeout(timeout)
            .pool_max_idle_per_host(64)
            .pool_idle_timeout(Duration::from_secs(30))
            .redirect(reqwest::redirect::Policy::none());
        if !fognas_proto::use_system_proxy() {
            builder = builder.no_proxy();
        }

        if let Some(ca) = ca_file {
            if !ca.is_file() {
                anyhow::bail!("configured control-plane CA bundle does not exist: {}", ca.display());
            }
            let pem = std::fs::read(ca)?;
            for cert in Certificate::from_pem_bundle(&pem)? {
                builder = builder.add_root_certificate(cert);
            }
        }

        let trimmed = control_url.trim().trim_end_matches('/');
        let api_base = if trimmed.ends_with("/api") {
            trimmed.to_string()
        } else {
            format!("{trimmed}/api")
        };

        Ok(Self {
            api_base,
            node_token: node_token.to_string(),
            http: builder.build()?,
            batch_progress_supported: AtomicBool::new(true),
            use_legacy_relay_v2_prefix: AtomicBool::new(false),
            v1_plans_supported: AtomicBool::new(true),
        })
    }

    /// Wrap an existing `reqwest::Client` without allocating a second connection pool.
    pub fn from_client(control_url: &str, node_token: &str, http: Client) -> Self {
        let trimmed = control_url.trim().trim_end_matches('/');
        let api_base = if trimmed.ends_with("/api") {
            trimmed.to_string()
        } else {
            format!("{trimmed}/api")
        };
        Self {
            api_base,
            node_token: node_token.to_string(),
            http,
            batch_progress_supported: AtomicBool::new(true),
            use_legacy_relay_v2_prefix: AtomicBool::new(false),
            v1_plans_supported: AtomicBool::new(true),
        }
    }

    pub fn v1_plans_supported(&self) -> bool {
        self.v1_plans_supported.load(Ordering::Relaxed)
    }

    fn prefer_legacy_relay_v2(&self) -> bool {
        self.use_legacy_relay_v2_prefix.load(Ordering::Relaxed)
    }

    fn relay_v2_url(&self, canonical_suffix: &str, legacy_suffix: &str) -> (String, Option<String>) {
        if self.prefer_legacy_relay_v2() {
            (format!("{}/desktop/relay-v2{legacy_suffix}", self.api_base), None)
        } else {
            (
                format!("{}/relay-v2{canonical_suffix}", self.api_base),
                Some(format!("{}/desktop/relay-v2{legacy_suffix}", self.api_base)),
            )
        }
    }

    fn extract_error_detail(body: &serde_json::Value) -> String {
        if let Some(s) = body.get("detail").and_then(|v| v.as_str()) {
            return s.to_string();
        }
        if let Some(obj) = body.get("detail").and_then(|v| v.as_object()) {
            if let Some(msg) = obj.get("message").and_then(|v| v.as_str()) {
                return msg.to_string();
            }
            if let Some(code) = obj.get("code").and_then(|v| v.as_str()) {
                return code.to_string();
            }
        }
        String::new()
    }

    pub async fn list_claimable_plans(
        &self,
        consumer_id: &str,
        worker_id: &str,
        limit: usize,
    ) -> anyhow::Result<Vec<DownloadPlan>> {
        if !self.v1_plans_supported.load(Ordering::Relaxed) {
            return Ok(Vec::new());
        }
        let url = format!("{}/transfers/plans", self.api_base);
        let resp = self
            .http
            .get(&url)
            .header("X-Node-Token", &self.node_token)
            .query(&[
                ("consumer_id", consumer_id),
                ("status", "claimable"),
                ("worker_id", worker_id),
                ("limit", &limit.to_string()),
            ])
            .send()
            .await?;
        if matches!(
            resp.status(),
            StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED | StatusCode::GONE
        ) {
            if self.v1_plans_supported.swap(false, Ordering::Relaxed) {
                tracing::info!("control plane has no v1 transfer plans; disabling v1 plan polling");
            }
            return Ok(Vec::new());
        }
        if !resp.status().is_success() {
            anyhow::bail!("list_claimable_plans failed: HTTP {}", resp.status());
        }
        Ok(resp.json().await?)
    }

    pub async fn claim_plan(
        &self,
        plan_id: &str,
        worker_id: &str,
        lease_seconds: u64,
    ) -> anyhow::Result<DownloadPlan> {
        let enc = utf8_percent_encode(plan_id, NON_ALPHANUMERIC);
        let url = format!("{}/transfers/plans/{enc}/claim", self.api_base);
        let resp = self
            .http
            .post(&url)
            .header("X-Node-Token", &self.node_token)
            .json(&serde_json::json!({
                "worker_id": worker_id,
                "lease_seconds": lease_seconds,
            }))
            .send()
            .await?;
        if !resp.status().is_success() {
            anyhow::bail!("claim_plan({plan_id}) failed: HTTP {}", resp.status());
        }
        Ok(resp.json().await?)
    }

    pub async fn get_plan(&self, plan_id: &str) -> anyhow::Result<DownloadPlan> {
        let enc = utf8_percent_encode(plan_id, NON_ALPHANUMERIC);
        let url = format!("{}/transfers/plans/{enc}", self.api_base);
        let resp = self
            .http
            .get(&url)
            .header("X-Node-Token", &self.node_token)
            .send()
            .await?;
        if !resp.status().is_success() {
            anyhow::bail!("get_plan({plan_id}) failed: HTTP {}", resp.status());
        }
        Ok(resp.json().await?)
    }

    /// Push a batch of chunk progress events with automatic fallback to single-chunk PUT on 404/405.
    pub async fn report_chunk_progress_batch(
        &self,
        plan_id: &str,
        items: &[ChunkProgressItem],
    ) -> anyhow::Result<()> {
        if items.is_empty() {
            return Ok(());
        }
        let enc_plan = utf8_percent_encode(plan_id, NON_ALPHANUMERIC);

        if self.batch_progress_supported.load(Ordering::Relaxed) && items.len() > 1 {
            let url = format!(
                "{}/transfers/plans/{enc_plan}/chunks/progress-batch",
                self.api_base
            );
            for chunk in items.chunks(256) {
                let resp = self
                    .http
                    .put(&url)
                    .header("X-Node-Token", &self.node_token)
                    .json(&ChunkProgressBatchRequest {
                        items: chunk.to_vec(),
                    })
                    .send()
                    .await?;
                if matches!(
                    resp.status(),
                    StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED
                ) {
                    self.batch_progress_supported
                        .store(false, Ordering::Relaxed);
                    return self.report_chunks_individually(plan_id, items).await;
                }
                if !resp.status().is_success() {
                    let st = resp.status();
                    let body = resp.text().await.unwrap_or_default();
                    anyhow::bail!("progress-batch({plan_id}) failed: HTTP {st}: {body}");
                }
            }
            return Ok(());
        }

        self.report_chunks_individually(plan_id, items).await
    }

    async fn report_chunks_individually(
        &self,
        plan_id: &str,
        items: &[ChunkProgressItem],
    ) -> anyhow::Result<()> {
        let enc_plan = utf8_percent_encode(plan_id, NON_ALPHANUMERIC);
        for item in items {
            let enc_chunk = utf8_percent_encode(&item.chunk_id, NON_ALPHANUMERIC);
            let url = format!(
                "{}/transfers/plans/{enc_plan}/chunks/{enc_chunk}/progress",
                self.api_base
            );
            let resp = self
                .http
                .put(&url)
                .header("X-Node-Token", &self.node_token)
                .json(item)
                .send()
                .await?;
            if !resp.status().is_success() && !(resp.status() == StatusCode::CONFLICT && item.resumed)
            {
                let st = resp.status();
                let body = resp.text().await.unwrap_or_default();
                anyhow::bail!(
                    "chunk progress({plan_id}/{}) failed: HTTP {st}: {body}",
                    item.chunk_id,
                );
            }
        }
        Ok(())
    }

    pub async fn post_report(
        &self,
        plan_id: &str,
        payload: &TransferReportPayload,
    ) -> anyhow::Result<()> {
        let enc = utf8_percent_encode(plan_id, NON_ALPHANUMERIC);
        let url = format!("{}/transfers/plans/{enc}/reports", self.api_base);
        let resp = self
            .http
            .post(&url)
            .header("X-Node-Token", &self.node_token)
            .json(payload)
            .send()
            .await?;
        if !resp.status().is_success() {
            let st = resp.status();
            let body = resp.text().await.unwrap_or_default();
            anyhow::bail!("post_report({plan_id}) failed: HTTP {st}: {body}");
        }
        Ok(())
    }

    pub async fn report_data_plane_status(
        &self,
        payload: &DataPlaneStatusPayload,
    ) -> anyhow::Result<()> {
        let url = format!("{}/nodes/self/data-plane-status", self.api_base);
        let resp = self
            .http
            .put(&url)
            .header("X-Node-Token", &self.node_token)
            .json(payload)
            .send()
            .await?;
        if !resp.status().is_success() {
            anyhow::bail!("data-plane-status failed: HTTP {}", resp.status());
        }
        Ok(())
    }

    /// Claim immediately available v2 Cut-Through Relay sessions (prefers `/api/relay-v2/pending`,
    /// falling back to `/api/desktop/relay-v2/pending` on older control planes).
    pub async fn claim_pending_relay_v2(
        &self,
        consumer_id: &str,
        worker_id: &str,
        limit: usize,
    ) -> anyhow::Result<Vec<RelayV2PendingSession>> {
        self.claim_pending_relay_v2_with_pause(consumer_id, worker_id, limit, None)
            .await
    }

    pub async fn claim_pending_relay_v2_with_pause(
        &self,
        consumer_id: &str,
        worker_id: &str,
        limit: usize,
        paused: Option<bool>,
    ) -> anyhow::Result<Vec<RelayV2PendingSession>> {
        let limit_s = limit.to_string();
        let mut query = vec![
            ("consumer_id", consumer_id.to_string()),
            ("worker_id", worker_id.to_string()),
            ("limit", limit_s),
        ];
        if let Some(p) = paused {
            query.push(("paused", if p { "true" } else { "false" }.to_string()));
        }

        let (primary, fallback) = self.relay_v2_url("/pending", "/pending");
        let mut resp = self
            .http
            .get(&primary)
            .header("X-Node-Token", &self.node_token)
            .query(&query)
            .send()
            .await?;
        if matches!(resp.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
            if let Some(legacy_url) = fallback {
                let retry = self
                    .http
                    .get(&legacy_url)
                    .header("X-Node-Token", &self.node_token)
                    .query(&query)
                    .send()
                    .await?;
                if !matches!(retry.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
                    self.use_legacy_relay_v2_prefix.store(true, Ordering::Relaxed);
                }
                resp = retry;
            }
        }
        if matches!(resp.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
            return Ok(Vec::new());
        }
        if !resp.status().is_success() {
            anyhow::bail!("claim_pending_relay_v2 failed: HTTP {}", resp.status());
        }
        Ok(resp.json().await?)
    }

    /// Claim D7 client-to-client transfer jobs this source client should push
    /// (prefers `/api/relay-v2/send-pending`, falling back to `/api/desktop/relay-v2/fetch-pending`).
    pub async fn claim_relay_v2_fetches(
        &self,
        consumer_id: &str,
        limit: usize,
    ) -> anyhow::Result<Vec<RelayV2FetchJob>> {
        let limit_s = limit.to_string();
        let query = [("consumer_id", consumer_id), ("limit", limit_s.as_str())];
        let (primary, fallback) = self.relay_v2_url("/send-pending", "/fetch-pending");
        let mut resp = self
            .http
            .get(&primary)
            .header("X-Node-Token", &self.node_token)
            .query(&query)
            .send()
            .await?;
        if matches!(resp.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
            if let Some(legacy_url) = fallback {
                let retry = self
                    .http
                    .get(&legacy_url)
                    .header("X-Node-Token", &self.node_token)
                    .query(&query)
                    .send()
                    .await?;
                if !matches!(retry.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
                    self.use_legacy_relay_v2_prefix.store(true, Ordering::Relaxed);
                }
                resp = retry;
            }
        }
        if matches!(resp.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
            return Ok(Vec::new());
        }
        if !resp.status().is_success() {
            anyhow::bail!("claim_relay_v2_fetches failed: HTTP {}", resp.status());
        }
        Ok(resp.json().await?)
    }

    /// Open the relay session for a claimed D7 transfer (or legacy fetch); returns the push routes.
    #[allow(clippy::too_many_arguments)]
    pub async fn start_relay_v2_transfer(
        &self,
        fetch_id: &str,
        chunk_size: u64,
        blake3_hash: Option<&str>,
        dynamic_routing: bool,
        max_providers: usize,
        size_bytes: Option<u64>,
        content_hash: Option<&str>,
        file_name: Option<&str>,
    ) -> anyhow::Result<RelayV2InitResponse> {
        let enc = utf8_percent_encode(fetch_id, NON_ALPHANUMERIC);
        let (primary, fallback) = self.relay_v2_url(
            &format!("/transfers/{enc}/start"),
            &format!("/fetch/{enc}/start"),
        );

        let mut payload = serde_json::json!({
            "chunk_size": chunk_size,
            "blake3_hash": blake3_hash,
            "dynamic_routing": dynamic_routing,
            "max_providers": max_providers.clamp(1, 8),
        });
        if let Some(obj) = payload.as_object_mut() {
            if let Some(sz) = size_bytes {
                obj.insert("size_bytes".into(), serde_json::json!(sz));
            }
            if let Some(hash) = content_hash {
                obj.insert("content_hash".into(), serde_json::json!(hash));
            }
            if let Some(name) = file_name {
                obj.insert("file_name".into(), serde_json::json!(name));
            }
        }

        let mut resp = self
            .http
            .post(&primary)
            .header("X-Node-Token", &self.node_token)
            .json(&payload)
            .send()
            .await?;
        if matches!(resp.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
            if let Some(legacy_url) = fallback {
                let legacy_payload = serde_json::json!({
                    "chunk_size": chunk_size,
                    "blake3_hash": blake3_hash,
                    "dynamic_routing": dynamic_routing,
                    "max_providers": max_providers.clamp(1, 8),
                });
                let retry = self
                    .http
                    .post(&legacy_url)
                    .header("X-Node-Token", &self.node_token)
                    .json(&legacy_payload)
                    .send()
                    .await?;
                if !matches!(retry.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
                    self.use_legacy_relay_v2_prefix.store(true, Ordering::Relaxed);
                }
                resp = retry;
            }
        }
        let status = resp.status();
        if !status.is_success() {
            let body: serde_json::Value = resp.json().await.unwrap_or_default();
            let detail = Self::extract_error_detail(&body);
            anyhow::bail!("start_relay_v2_transfer({fetch_id}) failed: HTTP {status} {detail}");
        }
        Ok(resp.json().await?)
    }

    /// Legacy signature kept for existing callers/tests.
    pub async fn start_relay_v2_fetch(
        &self,
        fetch_id: &str,
        chunk_size: u64,
        blake3_hash: Option<&str>,
        dynamic_routing: bool,
        max_providers: usize,
    ) -> anyhow::Result<RelayV2InitResponse> {
        self.start_relay_v2_transfer(
            fetch_id,
            chunk_size,
            blake3_hash,
            dynamic_routing,
            max_providers,
            None,
            None,
            None,
        )
        .await
    }

    /// Announce micro-chunks dynamically pushed into provider RAM during a dynamic-routing session.
    pub async fn post_relay_v2_chunks_ready(
        &self,
        transfer_id: &str,
        payload: &RelayV2ChunksReadyRequest,
    ) -> anyhow::Result<()> {
        let enc = utf8_percent_encode(transfer_id, NON_ALPHANUMERIC);
        let suffix = format!("/{enc}/chunks-ready");
        let (primary, fallback) = self.relay_v2_url(&suffix, &suffix);
        let mut resp = self
            .http
            .post(&primary)
            .header("X-Node-Token", &self.node_token)
            .timeout(Duration::from_secs(15))
            .json(payload)
            .send()
            .await?;
        if matches!(resp.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
            if let Some(legacy_url) = fallback {
                let retry = self
                    .http
                    .post(&legacy_url)
                    .header("X-Node-Token", &self.node_token)
                    .timeout(Duration::from_secs(15))
                    .json(payload)
                    .send()
                    .await?;
                if !matches!(retry.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
                    self.use_legacy_relay_v2_prefix.store(true, Ordering::Relaxed);
                }
                resp = retry;
            }
        }
        if !resp.status().is_success() {
            let st = resp.status();
            let body = resp.text().await.unwrap_or_default();
            anyhow::bail!("post_relay_v2_chunks_ready({transfer_id}) failed: HTTP {st}: {body}");
        }
        Ok(())
    }

    /// Poll dynamically pushed ready `(chunk_index, provider_id)` entries appended after `after`.
    pub async fn get_relay_v2_chunks_ready(
        &self,
        transfer_id: &str,
        after: usize,
    ) -> anyhow::Result<RelayV2ChunksReadyResponse> {
        let enc = utf8_percent_encode(transfer_id, NON_ALPHANUMERIC);
        let suffix = format!("/{enc}/chunks-ready");
        let (primary, fallback) = self.relay_v2_url(&suffix, &suffix);
        let after_s = after.to_string();
        let mut resp = self
            .http
            .get(&primary)
            .header("X-Node-Token", &self.node_token)
            .timeout(Duration::from_secs(15))
            .query(&[("after", after_s.as_str())])
            .send()
            .await?;
        if matches!(resp.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
            if let Some(legacy_url) = fallback {
                let retry = self
                    .http
                    .get(&legacy_url)
                    .header("X-Node-Token", &self.node_token)
                    .timeout(Duration::from_secs(15))
                    .query(&[("after", after_s.as_str())])
                    .send()
                    .await?;
                if !matches!(retry.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
                    self.use_legacy_relay_v2_prefix.store(true, Ordering::Relaxed);
                }
                resp = retry;
            }
        }
        if !resp.status().is_success() {
            let st = resp.status();
            let body = resp.text().await.unwrap_or_default();
            anyhow::bail!("get_relay_v2_chunks_ready({transfer_id}) failed: HTTP {st}: {body}");
        }
        Ok(resp.json().await?)
    }

    /// Legacy requester fetch call (for older control planes).
    pub async fn request_relay_v2_fetch(
        &self,
        content_hash: &str,
        source_node_id: Option<&str>,
    ) -> anyhow::Result<RelayV2FetchStatus> {
        let url = format!("{}/desktop/relay-v2/fetch", self.api_base);
        let resp = self
            .http
            .post(&url)
            .header("X-Node-Token", &self.node_token)
            .json(&serde_json::json!({ "content_hash": content_hash, "source_node_id": source_node_id }))
            .send()
            .await?;
        let status = resp.status();
        if !status.is_success() {
            let body: serde_json::Value = resp.json().await.unwrap_or_default();
            let detail = Self::extract_error_detail(&body);
            anyhow::bail!(
                "{}",
                if detail.is_empty() {
                    format!("fetch request failed: HTTP {status}")
                } else {
                    detail
                }
            );
        }
        Ok(resp.json().await?)
    }

    pub async fn get_relay_v2_fetch(&self, fetch_id: &str) -> anyhow::Result<RelayV2FetchStatus> {
        let enc = utf8_percent_encode(fetch_id, NON_ALPHANUMERIC);
        let (primary, fallback) =
            self.relay_v2_url(&format!("/transfers/{enc}"), &format!("/fetch/{enc}"));
        let mut resp = self
            .http
            .get(&primary)
            .header("X-Node-Token", &self.node_token)
            .send()
            .await?;
        if matches!(resp.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
            if let Some(legacy_url) = fallback {
                let retry = self
                    .http
                    .get(&legacy_url)
                    .header("X-Node-Token", &self.node_token)
                    .send()
                    .await?;
                if !matches!(retry.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
                    self.use_legacy_relay_v2_prefix.store(true, Ordering::Relaxed);
                }
                resp = retry;
            }
        }
        if !resp.status().is_success() {
            anyhow::bail!("get_relay_v2_fetch({fetch_id}) failed: HTTP {}", resp.status());
        }
        Ok(resp.json().await?)
    }

    /// Tell the control plane this source client cannot send the transfer, and why.
    pub async fn fail_relay_v2_fetch(&self, fetch_id: &str, error: &str) -> anyhow::Result<()> {
        let enc = utf8_percent_encode(fetch_id, NON_ALPHANUMERIC);
        let (primary, fallback) = self.relay_v2_url(
            &format!("/transfers/{enc}/fail"),
            &format!("/fetch/{enc}/fail"),
        );
        let body = serde_json::json!({ "error": error });
        let mut resp = self
            .http
            .post(&primary)
            .header("X-Node-Token", &self.node_token)
            .json(&body)
            .send()
            .await?;
        if matches!(resp.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
            if let Some(legacy_url) = fallback {
                let retry = self
                    .http
                    .post(&legacy_url)
                    .header("X-Node-Token", &self.node_token)
                    .json(&body)
                    .send()
                    .await?;
                if !matches!(retry.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
                    self.use_legacy_relay_v2_prefix.store(true, Ordering::Relaxed);
                }
                resp = retry;
            }
        }
        if !resp.status().is_success() {
            anyhow::bail!("fail_relay_v2_fetch({fetch_id}) failed: HTTP {}", resp.status());
        }
        Ok(())
    }

    /// Page through landings the control plane records on this device (`None` on split/newer control
    /// planes where `/landings-audit` returns 404/405).
    pub async fn list_relay_v2_landings_for_audit(
        &self,
        node_id: &str,
        after_id: i64,
        limit: usize,
    ) -> anyhow::Result<Option<RelayV2LandingAuditPage>> {
        let query = [
            ("node_id", node_id.to_string()),
            ("after_id", after_id.to_string()),
            ("limit", limit.to_string()),
        ];
        let (primary, fallback) = self.relay_v2_url("/landings-audit", "/landings-audit");
        let mut resp = self
            .http
            .get(&primary)
            .header("X-Node-Token", &self.node_token)
            .timeout(Duration::from_secs(30))
            .query(&query)
            .send()
            .await?;
        if matches!(resp.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
            if let Some(legacy_url) = fallback {
                resp = self
                    .http
                    .get(&legacy_url)
                    .header("X-Node-Token", &self.node_token)
                    .timeout(Duration::from_secs(30))
                    .query(&query)
                    .send()
                    .await?;
            }
        }
        if matches!(
            resp.status(),
            StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED | StatusCode::GONE
        ) {
            return Ok(None);
        }
        if !resp.status().is_success() {
            anyhow::bail!("list_relay_v2_landings_for_audit failed: HTTP {}", resp.status());
        }
        Ok(Some(resp.json().await?))
    }

    /// Tell the control plane which recorded landings are no longer on this device.
    pub async fn report_relay_v2_missing_landings(
        &self,
        node_id: &str,
        missing: &[RelayV2LandingMissing],
    ) -> anyhow::Result<u64> {
        let (primary, fallback) = self.relay_v2_url("/landings-audit", "/landings-audit");
        let payload = serde_json::json!({ "node_id": node_id, "missing": missing });
        let mut resp = self
            .http
            .post(&primary)
            .header("X-Node-Token", &self.node_token)
            .timeout(Duration::from_secs(30))
            .json(&payload)
            .send()
            .await?;
        if matches!(resp.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
            if let Some(legacy_url) = fallback {
                resp = self
                    .http
                    .post(&legacy_url)
                    .header("X-Node-Token", &self.node_token)
                    .timeout(Duration::from_secs(30))
                    .json(&payload)
                    .send()
                    .await?;
            }
        }
        if matches!(
            resp.status(),
            StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED | StatusCode::GONE
        ) {
            return Ok(0);
        }
        if !resp.status().is_success() {
            anyhow::bail!("report_relay_v2_missing_landings failed: HTTP {}", resp.status());
        }
        let body: serde_json::Value = resp.json().await.unwrap_or_default();
        Ok(body.get("removed").and_then(|v| v.as_u64()).unwrap_or(0))
    }

    /// Report v2 Cut-Through completion & verified landing back to control plane.
    pub async fn complete_relay_v2(
        &self,
        transfer_id: &str,
        payload: &RelayV2CompleteRequest,
    ) -> anyhow::Result<()> {
        let enc = utf8_percent_encode(transfer_id, NON_ALPHANUMERIC);
        let suffix = format!("/{enc}/complete");
        let (primary, fallback) = self.relay_v2_url(&suffix, &suffix);
        let mut resp = self
            .http
            .post(&primary)
            .header("X-Node-Token", &self.node_token)
            .json(payload)
            .send()
            .await?;
        if matches!(resp.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
            if let Some(legacy_url) = fallback {
                let retry = self
                    .http
                    .post(&legacy_url)
                    .header("X-Node-Token", &self.node_token)
                    .json(payload)
                    .send()
                    .await?;
                if !matches!(retry.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
                    self.use_legacy_relay_v2_prefix.store(true, Ordering::Relaxed);
                }
                resp = retry;
            }
        }
        if !resp.status().is_success() {
            anyhow::bail!("complete_relay_v2({transfer_id}) failed: HTTP {}", resp.status());
        }
        Ok(())
    }

    // -- D8 Mutual Control APIs (platform <-> client) ---------------------------

    /// Long-poll `GET /api/clients/self/commands/next?wait_seconds=...`.
    /// Returns `Ok(None)` on 204 No Content or 404/405 (older control planes).
    pub async fn poll_next_client_command(
        &self,
        wait_seconds: u64,
    ) -> anyhow::Result<Option<ClientCommandItem>> {
        let wait = wait_seconds.min(25);
        let url = format!("{}/clients/self/commands/next", self.api_base);
        let resp = self
            .http
            .get(&url)
            .header("X-Node-Token", &self.node_token)
            .timeout(Duration::from_secs(wait + 15))
            .query(&[("wait_seconds", wait.to_string())])
            .send()
            .await?;
        if matches!(
            resp.status(),
            StatusCode::NO_CONTENT | StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED
        ) {
            return Ok(None);
        }
        if !resp.status().is_success() {
            let st = resp.status();
            let body = resp.text().await.unwrap_or_default();
            anyhow::bail!("poll_next_client_command failed: HTTP {st}: {body}");
        }
        Ok(Some(resp.json().await?))
    }

    /// Report command execution result to `POST /api/clients/self/commands/{id}/result`.
    pub async fn submit_client_command_result(
        &self,
        command_id: &str,
        payload: &ClientCommandResultRequest,
    ) -> anyhow::Result<ClientCommandItem> {
        let enc = utf8_percent_encode(command_id, NON_ALPHANUMERIC);
        let url = format!("{}/clients/self/commands/{enc}/result", self.api_base);
        let resp = self
            .http
            .post(&url)
            .header("X-Node-Token", &self.node_token)
            .timeout(Duration::from_secs(20))
            .json(payload)
            .send()
            .await?;
        if !resp.status().is_success() {
            let st = resp.status();
            let body = resp.text().await.unwrap_or_default();
            anyhow::bail!("submit_client_command_result({command_id}) failed: HTTP {st}: {body}");
        }
        Ok(resp.json().await?)
    }

    /// Client-initiated D7 transfer (`POST /api/clients/self/transfers`).
    pub async fn create_self_transfer(
        &self,
        req: &ClientTransferCreateRequest,
    ) -> anyhow::Result<RelayV2FetchStatus> {
        let url = format!("{}/clients/self/transfers", self.api_base);
        let resp = self
            .http
            .post(&url)
            .header("X-Node-Token", &self.node_token)
            .json(req)
            .send()
            .await?;
        let status = resp.status();
        if !status.is_success() {
            let body: serde_json::Value = resp.json().await.unwrap_or_default();
            let detail = Self::extract_error_detail(&body);
            anyhow::bail!(
                "{}",
                if detail.is_empty() {
                    format!("create_self_transfer failed: HTTP {status}")
                } else {
                    detail
                }
            );
        }
        Ok(resp.json().await?)
    }

    /// Query one client-initiated transfer (`GET /api/clients/self/transfers/{id}`).
    pub async fn get_self_transfer(
        &self,
        transfer_job_id: &str,
    ) -> anyhow::Result<RelayV2FetchStatus> {
        let enc = utf8_percent_encode(transfer_job_id, NON_ALPHANUMERIC);
        let url = format!("{}/clients/self/transfers/{enc}", self.api_base);
        let resp = self
            .http
            .get(&url)
            .header("X-Node-Token", &self.node_token)
            .send()
            .await?;
        if !resp.status().is_success() {
            anyhow::bail!("get_self_transfer({transfer_job_id}) failed: HTTP {}", resp.status());
        }
        Ok(resp.json().await?)
    }

    /// Read-only relay health/load summary (`GET /api/relays`).
    pub async fn list_relays(&self) -> anyhow::Result<serde_json::Value> {
        let url = format!("{}/relays", self.api_base);
        let resp = self
            .http
            .get(&url)
            .header("X-Node-Token", &self.node_token)
            .send()
            .await?;
        if !resp.status().is_success() {
            anyhow::bail!("list_relays failed: HTTP {}", resp.status());
        }
        Ok(resp.json().await?)
    }

    /// Drain or undrain a relay node (`POST /api/clients/self/relay-actions`).
    pub async fn execute_self_relay_action(
        &self,
        req: &ClientRelayActionRequest,
    ) -> anyhow::Result<ClientRelayActionResponse> {
        let url = format!("{}/clients/self/relay-actions", self.api_base);
        let resp = self
            .http
            .post(&url)
            .header("X-Node-Token", &self.node_token)
            .json(req)
            .send()
            .await?;
        let status = resp.status();
        if !status.is_success() {
            let body: serde_json::Value = resp.json().await.unwrap_or_default();
            let detail = Self::extract_error_detail(&body);
            anyhow::bail!(
                "{}",
                if detail.is_empty() {
                    format!("execute_self_relay_action failed: HTTP {status}")
                } else {
                    detail
                }
            );
        }
        Ok(resp.json().await?)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::extract::Query;
    use axum::routing::{get, post};
    use axum::{Json, Router};
    use std::collections::HashMap;
    use std::sync::{Arc, Mutex};

    #[tokio::test]
    async fn relay_v2_client_uses_canonical_routes_and_handles_404_landings_audit() {
        let hits: Arc<Mutex<Vec<String>>> = Arc::default();
        let hits_pending = Arc::clone(&hits);
        let hits_send = Arc::clone(&hits);
        let hits_audit = Arc::clone(&hits);

        let app = Router::new()
            .route(
                "/api/relay-v2/pending",
                get(move |Query(q): Query<HashMap<String, String>>| {
                    let h = Arc::clone(&hits_pending);
                    async move {
                        h.lock()
                            .unwrap()
                            .push(format!("pending:paused={}", q.get("paused").cloned().unwrap_or_default()));
                        Json(serde_json::json!([]))
                    }
                }),
            )
            .route(
                "/api/relay-v2/send-pending",
                get(move || {
                    let h = Arc::clone(&hits_send);
                    async move {
                        h.lock().unwrap().push("send-pending".into());
                        Json(serde_json::json!([
                            {
                                "fetch_id": "job-1",
                                "transfer_job_id": "job-1",
                                "content_hash": "",
                                "size_bytes": 0,
                                "file_name": "a.bin",
                                "source_path": "/data/a.bin",
                                "requester_node_id": "client-b",
                                "target_node_id": "client-b"
                            }
                        ]))
                    }
                }),
            )
            .route(
                "/api/relay-v2/landings-audit",
                get(move || {
                    let h = Arc::clone(&hits_audit);
                    async move {
                        h.lock().unwrap().push("audit-404".into());
                        StatusCode::NOT_FOUND
                    }
                }),
            );

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(listener, app).await.unwrap();
        });

        let client = ControlClient::new(&format!("http://{addr}"), "tok", None, Duration::from_secs(5)).unwrap();
        let sessions = client
            .claim_pending_relay_v2_with_pause("client-a", "w1", 0, Some(true))
            .await
            .unwrap();
        assert!(sessions.is_empty());

        let jobs = client.claim_relay_v2_fetches("client-a", 4).await.unwrap();
        assert_eq!(jobs.len(), 1);
        assert_eq!(jobs[0].fetch_id, "job-1");
        assert_eq!(jobs[0].size_bytes, 0);

        let audit = crate::landing_audit::run_landing_audit(&client, "client-a")
            .await
            .unwrap();
        assert!(audit.unsupported);
        assert!(!client.prefer_legacy_relay_v2());

        let recorded = hits.lock().unwrap().clone();
        assert!(recorded.contains(&"pending:paused=true".to_string()));
        assert!(recorded.contains(&"send-pending".to_string()));
        assert!(recorded.contains(&"audit-404".to_string()));
    }

    #[tokio::test]
    async fn relay_v2_client_falls_back_to_legacy_desktop_prefix_on_404() {
        let app = Router::new()
            .route(
                "/api/desktop/relay-v2/pending",
                get(|| async { Json(serde_json::json!([])) }),
            )
            .route(
                "/api/desktop/relay-v2/fetch-pending",
                get(|| async {
                    Json(serde_json::json!([
                        {
                            "fetch_id": "legacy-1",
                            "content_hash": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                            "size_bytes": 123,
                            "file_name": "legacy.bin",
                            "source_path": "/vol/legacy.bin",
                            "requester_node_id": "nas-b"
                        }
                    ]))
                }),
            )
            .route(
                "/api/desktop/relay-v2/fetch/:id/fail",
                post(|| async { Json(serde_json::json!({"status": "failed"})) }),
            );

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(listener, app).await.unwrap();
        });

        let client = ControlClient::new(&format!("http://{addr}"), "tok", None, Duration::from_secs(5)).unwrap();
        assert!(!client.prefer_legacy_relay_v2());
        let jobs = client.claim_relay_v2_fetches("nas-a", 4).await.unwrap();
        assert_eq!(jobs.len(), 1);
        assert_eq!(jobs[0].fetch_id, "legacy-1");
        assert!(client.prefer_legacy_relay_v2());
        client.fail_relay_v2_fetch("legacy-1", "test").await.unwrap();
    }
}
