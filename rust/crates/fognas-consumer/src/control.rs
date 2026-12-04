//! Pooled Keep-Alive HTTP/2 + rustls Control-Plane API client.

use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

use fognas_proto::schema::{
    ChunkProgressBatchRequest, ChunkProgressItem, DataPlaneStatusPayload, DownloadPlan,
    RelayV2ChunksReadyRequest, RelayV2ChunksReadyResponse, RelayV2CompleteRequest,
    RelayV2FetchJob, RelayV2FetchStatus, RelayV2InitResponse, RelayV2LandingAuditPage,
    RelayV2LandingMissing, RelayV2PendingSession, TransferReportPayload,
};
use percent_encoding::{utf8_percent_encode, NON_ALPHANUMERIC};
use reqwest::{Certificate, Client, StatusCode};

pub const USER_AGENT: &str = "FogNAS-Rust-DataPlane/0.1.0";

pub struct ControlClient {
    api_base: String,
    node_token: String,
    http: Client,
    batch_progress_supported: AtomicBool,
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
        }
    }

    pub async fn list_claimable_plans(
        &self,
        consumer_id: &str,
        worker_id: &str,
        limit: usize,
    ) -> anyhow::Result<Vec<DownloadPlan>> {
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
                    // Fall through to single-item fallback for remaining items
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

    /// Claim immediately available v2 Cut-Through Relay sessions (returns empty vec on older control planes).
    pub async fn claim_pending_relay_v2(
        &self,
        consumer_id: &str,
        worker_id: &str,
        limit: usize,
    ) -> anyhow::Result<Vec<RelayV2PendingSession>> {
        let url = format!("{}/desktop/relay-v2/pending", self.api_base);
        let resp = self
            .http
            .get(&url)
            .header("X-Node-Token", &self.node_token)
            .query(&[
                ("consumer_id", consumer_id),
                ("worker_id", worker_id),
                ("limit", &limit.to_string()),
            ])
            .send()
            .await?;
        if matches!(resp.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
            return Ok(Vec::new());
        }
        if !resp.status().is_success() {
            anyhow::bail!("claim_pending_relay_v2 failed: HTTP {}", resp.status());
        }
        Ok(resp.json().await?)
    }

    /// Claim fetches this storage device should push to a requesting device
    /// (empty on control planes without fetch support).
    pub async fn claim_relay_v2_fetches(
        &self,
        consumer_id: &str,
        limit: usize,
    ) -> anyhow::Result<Vec<RelayV2FetchJob>> {
        let url = format!("{}/desktop/relay-v2/fetch-pending", self.api_base);
        let resp = self
            .http
            .get(&url)
            .header("X-Node-Token", &self.node_token)
            .query(&[("consumer_id", consumer_id), ("limit", &limit.to_string())])
            .send()
            .await?;
        if matches!(resp.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
            return Ok(Vec::new());
        }
        if !resp.status().is_success() {
            anyhow::bail!("claim_relay_v2_fetches failed: HTTP {}", resp.status());
        }
        Ok(resp.json().await?)
    }

    /// Open the relay session for a claimed fetch; returns the push routes toward the requester.
    pub async fn start_relay_v2_fetch(
        &self,
        fetch_id: &str,
        chunk_size: u64,
        blake3_hash: Option<&str>,
        dynamic_routing: bool,
        max_providers: usize,
    ) -> anyhow::Result<RelayV2InitResponse> {
        let enc = utf8_percent_encode(fetch_id, NON_ALPHANUMERIC);
        let url = format!("{}/desktop/relay-v2/fetch/{enc}/start", self.api_base);
        let resp = self
            .http
            .post(&url)
            .header("X-Node-Token", &self.node_token)
            .json(&serde_json::json!({
                "chunk_size": chunk_size,
                "blake3_hash": blake3_hash,
                "dynamic_routing": dynamic_routing,
                "max_providers": max_providers.clamp(1, 8),
            }))
            .send()
            .await?;
        let status = resp.status();
        if !status.is_success() {
            let body: serde_json::Value = resp.json().await.unwrap_or_default();
            let detail = body.get("detail").and_then(|v| v.as_str()).unwrap_or_default().to_string();
            anyhow::bail!("start_relay_v2_fetch({fetch_id}) failed: HTTP {status} {detail}");
        }
        Ok(resp.json().await?)
    }

    /// Announce micro-chunks dynamically pushed into provider RAM during a dynamic-routing session.
    pub async fn post_relay_v2_chunks_ready(
        &self,
        transfer_id: &str,
        payload: &RelayV2ChunksReadyRequest,
    ) -> anyhow::Result<()> {
        let enc = utf8_percent_encode(transfer_id, NON_ALPHANUMERIC);
        let url = format!("{}/desktop/relay-v2/{enc}/chunks-ready", self.api_base);
        let resp = self
            .http
            .post(&url)
            .header("X-Node-Token", &self.node_token)
            .timeout(Duration::from_secs(15))
            .json(payload)
            .send()
            .await?;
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
        let url = format!("{}/desktop/relay-v2/{enc}/chunks-ready", self.api_base);
        let resp = self
            .http
            .get(&url)
            .header("X-Node-Token", &self.node_token)
            .timeout(Duration::from_secs(15))
            .query(&[("after", after.to_string())])
            .send()
            .await?;
        if !resp.status().is_success() {
            let st = resp.status();
            let body = resp.text().await.unwrap_or_default();
            anyhow::bail!("get_relay_v2_chunks_ready({transfer_id}) failed: HTTP {st}: {body}");
        }
        Ok(resp.json().await?)
    }

    /// Ask the storage device holding `content_hash` to push it to this device. The error
    /// carries the control plane's refusal code (e.g. `source_relay_v2_offline`).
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
            let detail = body.get("detail").and_then(|v| v.as_str()).unwrap_or_default().to_string();
            anyhow::bail!("{}", if detail.is_empty() { format!("fetch request failed: HTTP {status}") } else { detail });
        }
        Ok(resp.json().await?)
    }

    pub async fn get_relay_v2_fetch(&self, fetch_id: &str) -> anyhow::Result<RelayV2FetchStatus> {
        let enc = utf8_percent_encode(fetch_id, NON_ALPHANUMERIC);
        let url = format!("{}/desktop/relay-v2/fetch/{enc}", self.api_base);
        let resp = self.http.get(&url).header("X-Node-Token", &self.node_token).send().await?;
        if !resp.status().is_success() {
            anyhow::bail!("get_relay_v2_fetch({fetch_id}) failed: HTTP {}", resp.status());
        }
        Ok(resp.json().await?)
    }

    /// Tell the requester this storage device cannot send the fetch, and why.
    pub async fn fail_relay_v2_fetch(&self, fetch_id: &str, error: &str) -> anyhow::Result<()> {
        let enc = utf8_percent_encode(fetch_id, NON_ALPHANUMERIC);
        let url = format!("{}/desktop/relay-v2/fetch/{enc}/fail", self.api_base);
        let resp = self
            .http
            .post(&url)
            .header("X-Node-Token", &self.node_token)
            .json(&serde_json::json!({ "error": error }))
            .send()
            .await?;
        if !resp.status().is_success() {
            anyhow::bail!("fail_relay_v2_fetch({fetch_id}) failed: HTTP {}", resp.status());
        }
        Ok(())
    }

    /// Page through the landings the control plane records on this storage device
    /// (`None` on control planes without the audit routes).
    pub async fn list_relay_v2_landings_for_audit(
        &self,
        node_id: &str,
        after_id: i64,
        limit: usize,
    ) -> anyhow::Result<Option<RelayV2LandingAuditPage>> {
        let url = format!("{}/desktop/relay-v2/landings-audit", self.api_base);
        let resp = self
            .http
            .get(&url)
            .header("X-Node-Token", &self.node_token)
            .timeout(Duration::from_secs(30))
            .query(&[
                ("node_id", node_id.to_string()),
                ("after_id", after_id.to_string()),
                ("limit", limit.to_string()),
            ])
            .send()
            .await?;
        if matches!(resp.status(), StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED) {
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
        let url = format!("{}/desktop/relay-v2/landings-audit", self.api_base);
        let resp = self
            .http
            .post(&url)
            .header("X-Node-Token", &self.node_token)
            .timeout(Duration::from_secs(30))
            .json(&serde_json::json!({ "node_id": node_id, "missing": missing }))
            .send()
            .await?;
        if !resp.status().is_success() {
            anyhow::bail!("report_relay_v2_missing_landings failed: HTTP {}", resp.status());
        }
        let body: serde_json::Value = resp.json().await.unwrap_or_default();
        Ok(body.get("removed").and_then(|v| v.as_u64()).unwrap_or(0))
    }

    /// Report v2 Cut-Through completion & verified NAS landing back to control plane.
    pub async fn complete_relay_v2(
        &self,
        transfer_id: &str,
        payload: &RelayV2CompleteRequest,
    ) -> anyhow::Result<()> {
        let enc = utf8_percent_encode(transfer_id, NON_ALPHANUMERIC);
        let url = format!("{}/desktop/relay-v2/{enc}/complete", self.api_base);
        let resp = self
            .http
            .post(&url)
            .header("X-Node-Token", &self.node_token)
            .json(payload)
            .send()
            .await?;
        if !resp.status().is_success() {
            anyhow::bail!("complete_relay_v2({transfer_id}) failed: HTTP {}", resp.status());
        }
        Ok(())
    }
}
