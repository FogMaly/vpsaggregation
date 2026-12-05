//! Control-plane & Provider v1/v2 JSON wire schemas.

use std::collections::HashMap;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::error::ProtoError;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DownloadPlan {
    pub plan_id: String,
    #[serde(default)]
    pub request_id: Option<String>,
    pub consumer_id: String,
    pub content_hash: String,
    #[serde(default)]
    pub file_name: Option<String>,
    #[serde(default)]
    pub target_folder: Option<String>,
    #[serde(default)]
    pub target_volume: Option<String>,
    #[serde(default)]
    pub target_account: Option<String>,
    #[serde(default)]
    pub strategy: Option<String>,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub claimed_by: Option<String>,
    #[serde(default)]
    pub total_bytes: u64,
    #[serde(default)]
    pub requested_offset: u64,
    #[serde(default)]
    pub requested_length: Option<u64>,
    #[serde(default)]
    pub parallelism: Option<usize>,
    #[serde(default)]
    pub chunk_reassignment: Option<bool>,
    #[serde(default)]
    pub selected_providers: Option<Vec<PlannedProvider>>,
    #[serde(default)]
    pub selected_providers_json: Option<Value>,
    #[serde(default)]
    pub chunks: Option<Vec<PlannedChunk>>,
    #[serde(default)]
    pub chunks_json: Option<Value>,
    #[serde(default)]
    pub auth_tokens: Option<HashMap<String, ProviderAuthToken>>,
    #[serde(default)]
    pub auth_tokens_json: Option<Value>,
}

impl DownloadPlan {
    pub fn effective_length(&self) -> u64 {
        self.requested_length.unwrap_or(self.total_bytes)
    }

    pub fn parse_providers(&self) -> Result<Vec<PlannedProvider>, ProtoError> {
        if let Some(list) = &self.selected_providers {
            return Ok(list.clone());
        }
        parse_embedded_json(&self.selected_providers_json)
    }

    pub fn parse_chunks(&self) -> Result<Vec<PlannedChunk>, ProtoError> {
        if let Some(list) = &self.chunks {
            return Ok(list.clone());
        }
        parse_embedded_json(&self.chunks_json)
    }

    pub fn parse_auth_tokens(&self) -> Result<HashMap<String, ProviderAuthToken>, ProtoError> {
        if let Some(map) = &self.auth_tokens {
            return Ok(map.clone());
        }
        parse_embedded_json(&self.auth_tokens_json)
    }
}

fn parse_embedded_json<T>(raw: &Option<Value>) -> Result<T, ProtoError>
where
    T: for<'de> Deserialize<'de> + Default,
{
    match raw {
        None | Some(Value::Null) => Ok(T::default()),
        Some(Value::String(s)) if s.trim().is_empty() => Ok(T::default()),
        Some(Value::String(s)) => Ok(serde_json::from_str(s)?),
        Some(other) => Ok(serde_json::from_value(other.clone())?),
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct RateAllocation {
    #[serde(default)]
    pub parallelism_cap: Option<usize>,
    #[serde(default)]
    pub target_mbps: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EndpointCandidate {
    #[serde(default)]
    pub url: Option<String>,
    #[serde(default)]
    pub endpoint: Option<String>,
    #[serde(default)]
    pub candidate_index: Option<usize>,
    #[serde(default)]
    pub transport_mode: Option<String>,
    #[serde(default)]
    pub path_type: Option<String>,
}

impl EndpointCandidate {
    pub fn resolved_url(&self) -> Option<&str> {
        self.url
            .as_deref()
            .or(self.endpoint.as_deref())
            .map(str::trim)
            .filter(|s| !s.is_empty())
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PlannedProvider {
    pub provider_id: String,
    #[serde(default)]
    pub parallelism_cap: Option<usize>,
    #[serde(default)]
    pub rate_allocation: Option<RateAllocation>,
    #[serde(default)]
    pub endpoint_candidates: Vec<EndpointCandidate>,
    #[serde(default)]
    pub endpoint: Option<String>,
}

impl PlannedProvider {
    pub fn effective_parallelism_cap(&self) -> usize {
        self.rate_allocation
            .as_ref()
            .and_then(|r| r.parallelism_cap)
            .or(self.parallelism_cap)
            .unwrap_or(4)
            .clamp(1, 16)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PlannedChunk {
    pub chunk_id: String,
    #[serde(default)]
    pub ordinal: usize,
    pub offset: u64,
    pub length: u64,
    pub provider_id: String,
    #[serde(default)]
    pub alternate_provider_ids: Vec<String>,
    #[serde(default)]
    pub sha256: Option<String>,
    #[serde(default)]
    pub blake3: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderAuthToken {
    pub token: String,
    #[serde(default)]
    pub expires_at: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChunkProgressItem {
    pub chunk_id: String,
    pub worker_id: String,
    pub bytes_completed: u64,
    pub status: String,
    pub attempt_scope: String,
    pub attempt_id: String,
    pub provider_id: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub endpoint_candidate_index: Option<usize>,
    pub resumed: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error_code: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error_message: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChunkProgressBatchRequest {
    pub items: Vec<ChunkProgressItem>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReportRangeMeta {
    pub offset: u64,
    pub length: u64,
    pub total_bytes: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct SchedulerReportMeta {
    pub engine: String,
    pub provider_rates_mbps: HashMap<String, f64>,
    pub hedged_wins: u64,
    pub split_wins: u64,
    pub reassigned_chunks: u64,
    pub active_lanes_peak: usize,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TransferReportMetadata {
    pub output_path: Option<String>,
    pub library_path: Option<String>,
    pub content_hash: String,
    pub actual_hash: Option<String>,
    pub full_hash_verified: bool,
    pub partial_range: bool,
    pub verification: String,
    pub verified_chunk_count: usize,
    pub chunk_count: usize,
    pub resumed_chunk_count: usize,
    pub range: ReportRangeMeta,
    pub providers_used: HashMap<String, String>,
    pub endpoints_used: HashMap<String, Value>,
    pub providers_failed: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub scheduler: Option<SchedulerReportMeta>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub unpacked_bundle_files: Option<Vec<String>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TransferReportPayload {
    pub plan_id: String,
    pub participant_id: String,
    pub bytes_transferred: u64,
    pub duration_ms: u64,
    pub avg_mbps: f64,
    pub success: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error_code: Option<String>,
    pub metadata_json: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DataPlaneStatusPayload {
    pub sequence: u64,
    pub release_sha256: String,
    pub process_id: u32,
    pub process_started_at_unix: i64,
    pub observed_at_unix: i64,
    pub modes: Vec<String>,
    pub reported_up: bool,
    pub provider_status: String,
    pub consumer_status: String,
    pub promotion_status: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub provider_endpoint: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FileManifest {
    pub content_hash: String,
    pub size_bytes: u64,
    pub file_name: String,
    pub mime_type: String,
    pub chunk_size: u64,
    pub chunk_hashes: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub blake3_hash: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub created_by: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderHealthResponse {
    pub status: String,
    pub upload_capable: bool,
    pub engine: String,
    pub relay_v2: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub node_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub instance: Option<String>,
    pub relay_ram_bytes: u64,
    pub relay_chunks_cached: usize,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RelayChunkPutResponse {
    pub transfer_id: String,
    pub chunk_index: u32,
    pub bytes_written: u64,
    pub sha256: String,
    pub blake3: String,
    pub storage_tier: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AssembleChunkSource {
    pub url: String,
    pub token: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AssembleRequest {
    pub content_hash: String,
    pub file_name: String,
    pub size_bytes: u64,
    pub chunk_size: u64,
    pub total_chunks: u32,
    #[serde(default)]
    pub chunk_sources: HashMap<String, AssembleChunkSource>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AssembleResponse {
    pub upload_id: String,
    pub content_hash: String,
    pub file_name: String,
    pub size_bytes: u64,
    pub local_chunks: u32,
    pub peer_chunks: u32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RelayV2ChunkRoute {
    pub chunk_index: u32,
    pub offset: u64,
    pub length: u64,
    pub provider_ids: Vec<String>,
    #[serde(default)]
    pub tail_mirrored: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RelayV2UploaderProvider {
    pub provider_id: String,
    pub put_url_template: String,
    #[serde(default = "default_cap")]
    pub parallelism_cap: usize,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub rate_limit_mbps: Option<f64>,
    pub relay_put_token: String,
    #[serde(default)]
    pub expires_at: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RelayV2ConsumerProvider {
    pub provider_id: String,
    pub get_url_template: String,
    pub delete_url_template: String,
    #[serde(default = "default_cap")]
    pub parallelism_cap: usize,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub rate_limit_mbps: Option<f64>,
    pub relay_get_token: String,
    pub relay_ack_token: String,
    #[serde(default)]
    pub expires_at: Option<String>,
}

fn default_cap() -> usize {
    4
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RelayV2InitResponse {
    pub transfer_id: String,
    pub mode: String,
    pub file_name: String,
    pub size_bytes: u64,
    pub content_hash: String,
    #[serde(default)]
    pub blake3_hash: Option<String>,
    pub chunk_size: u64,
    pub total_chunks: u32,
    pub target_node_id: String,
    #[serde(default)]
    pub target_folder: Option<String>,
    #[serde(default)]
    pub is_micro_bundle: bool,
    #[serde(default)]
    pub dynamic_routing: bool,
    pub status: String,
    #[serde(default)]
    pub tail_mirrored_chunks: u32,
    /// Lifetime the uploader asks providers to keep each chunk (`X-Relay-TTL-Seconds`).
    #[serde(default)]
    pub relay_chunk_ttl_seconds: Option<u64>,
    pub providers: Vec<RelayV2UploaderProvider>,
    pub chunk_routes: Vec<RelayV2ChunkRoute>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RelayV2PendingSession {
    pub transfer_id: String,
    pub file_name: String,
    pub size_bytes: u64,
    pub content_hash: String,
    #[serde(default)]
    pub blake3_hash: Option<String>,
    pub chunk_size: u64,
    pub total_chunks: u32,
    pub target_node_id: String,
    #[serde(default)]
    pub target_folder: Option<String>,
    #[serde(default)]
    pub is_micro_bundle: bool,
    #[serde(default)]
    pub dynamic_routing: bool,
    pub status: String,
    #[serde(default)]
    pub claimed_by: Option<String>,
    /// Set when the session delivers a fetch (storage device -> requesting device).
    #[serde(default)]
    pub fetch_id: Option<String>,
    pub providers: Vec<RelayV2ConsumerProvider>,
    pub chunk_routes: Vec<RelayV2ChunkRoute>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct RelayV2ReadyChunk {
    pub chunk_index: u32,
    pub provider_id: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct RelayV2ProviderStat {
    #[serde(default)]
    pub mbps: f64,
    #[serde(default)]
    pub chunks_ok: u64,
    #[serde(default)]
    pub chunks_failed: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RelayV2ChunksReadyRequest {
    #[serde(default)]
    pub chunks: Vec<RelayV2ReadyChunk>,
    #[serde(default)]
    pub uploader_done: bool,
    #[serde(default, skip_serializing_if = "HashMap::is_empty")]
    pub provider_stats: HashMap<String, RelayV2ProviderStat>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RelayV2ChunksReadyResponse {
    pub transfer_id: String,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub cursor: usize,
    #[serde(default)]
    pub uploader_done: bool,
    #[serde(default)]
    pub chunks: Vec<RelayV2ReadyChunk>,
}

/// Requester/initiator's view of a D7 client-to-client transfer:
/// `POST /api/relay-v2/transfers`, `GET /api/relay-v2/transfers/{id}` (and legacy `/fetch` alias).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RelayV2FetchStatus {
    pub fetch_id: String,
    #[serde(default)]
    pub transfer_job_id: Option<String>,
    /// queued | claimed | sending | landed | failed
    pub status: String,
    #[serde(default)]
    pub content_hash: String,
    #[serde(default)]
    pub size_bytes: u64,
    #[serde(default)]
    pub file_name: String,
    #[serde(default)]
    pub source_node_id: String,
    #[serde(default)]
    pub target_node_id: Option<String>,
    #[serde(default)]
    pub target_folder: Option<String>,
    #[serde(default)]
    pub transfer_id: Option<String>,
    #[serde(default)]
    pub bytes_transferred: u64,
    #[serde(default)]
    pub error: Option<String>,
}

/// A client-to-client transfer job this source client should push:
/// `GET /api/relay-v2/send-pending` (and legacy `GET /api/desktop/relay-v2/fetch-pending`).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RelayV2FetchJob {
    pub fetch_id: String,
    #[serde(default)]
    pub transfer_job_id: Option<String>,
    #[serde(default)]
    pub content_hash: String,
    #[serde(default)]
    pub size_bytes: u64,
    #[serde(default)]
    pub file_name: String,
    /// Local path on the source client to stream into the relay fabric.
    pub source_path: String,
    pub requester_node_id: String,
    #[serde(default)]
    pub target_node_id: Option<String>,
    #[serde(default)]
    pub target_folder: Option<String>,
    /// Optional subdirectory pull allowlist enforced on the canonicalized real path
    /// for cross-client pulls (blocks intra-volume symlink escapes).
    #[serde(default)]
    pub allowed_pull_prefixes: Option<Vec<String>>,
}

/// Platform -> client command item (`GET /api/clients/self/commands/next`).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ClientCommandItem {
    pub id: String,
    pub node_id: String,
    pub kind: String,
    #[serde(default)]
    pub args: serde_json::Value,
    pub status: String,
    #[serde(default)]
    pub created_by: String,
    #[serde(default)]
    pub created_at: Option<String>,
    #[serde(default)]
    pub claimed_at: Option<String>,
    #[serde(default)]
    pub finished_at: Option<String>,
    #[serde(default)]
    pub result: Option<serde_json::Value>,
}

/// Client execution result for a claimed command (`POST /api/clients/self/commands/{id}/result`).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ClientCommandResultRequest {
    pub status: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub result: Option<serde_json::Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

/// Client-initiated D7 transfer (`POST /api/clients/self/transfers`).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ClientTransferCreateRequest {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub source_node_id: Option<String>,
    pub target_node_id: String,
    pub source_path: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub file_name: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub size_bytes: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub content_hash: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub target_folder: Option<String>,
}

/// Client-initiated relay drain/undrain (`POST /api/clients/self/relay-actions`).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ClientRelayActionRequest {
    pub relay_id: String,
    pub action: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reason: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ClientRelayActionResponse {
    pub relay_id: String,
    pub action: String,
    pub relay_drained: bool,
    #[serde(default)]
    pub relay_drained_at: Option<String>,
    #[serde(default)]
    pub relay_drain_reason: Option<String>,
    #[serde(default)]
    pub relay_drained_by: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RelayV2CompleteRequest {
    pub success: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub landed_path: Option<String>,
    #[serde(default)]
    pub unpacked_files: Vec<String>,
    /// Per-file identity of an unpacked micro-bundle, so each member is recorded as landed.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub unpacked_entries: Vec<RelayV2UnpackedEntry>,
    pub bytes_transferred: u64,
    pub duration_ms: u64,
    pub avg_mbps: f64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    #[serde(default, skip_serializing_if = "HashMap::is_empty")]
    pub provider_stats: HashMap<String, RelayV2ProviderStat>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RelayV2UnpackedEntry {
    pub rel_path: String,
    pub landed_path: String,
    pub size_bytes: u64,
    /// `sha256:<hex>` of the member, re-computed while unpacking.
    pub content_hash: String,
}

/// One landing the control plane believes this storage device holds.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RelayV2LandingAuditItem {
    pub id: i64,
    pub landing_id: String,
    pub stored_path: String,
    pub size_bytes: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RelayV2LandingAuditPage {
    #[serde(default)]
    pub items: Vec<RelayV2LandingAuditItem>,
    #[serde(default)]
    pub next_after_id: Option<i64>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RelayV2LandingMissing {
    pub landing_id: String,
    /// `missing` or `size_changed`.
    pub reason: String,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_stringified_control_plane_plan_fields() {
        let raw = r#"{
            "plan_id": "plan_123",
            "consumer_id": "fs-cn-synology-sa6400",
            "content_hash": "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            "status": "running",
            "total_bytes": 16777216,
            "selected_providers_json": "[{\"provider_id\":\"p1\",\"parallelism_cap\":2,\"rate_allocation\":{\"parallelism_cap\":6},\"endpoint_candidates\":[{\"url\":\"https://p1.example/agent/files/x\"}]}]",
            "chunks_json": "[{\"chunk_id\":\"c0\",\"ordinal\":0,\"offset\":0,\"length\":8388608,\"provider_id\":\"p1\",\"alternate_provider_ids\":[\"p2\"]}]",
            "auth_tokens_json": "{\"p1\":{\"token\":\"tok-1\",\"expires_at\":\"2026-12-03T00:00:00Z\"}}"
        }"#;
        let plan: DownloadPlan = serde_json::from_str(raw).unwrap();
        let providers = plan.parse_providers().unwrap();
        assert_eq!(providers.len(), 1);
        assert_eq!(providers[0].effective_parallelism_cap(), 6);
        let chunks = plan.parse_chunks().unwrap();
        assert_eq!(chunks.len(), 1);
        assert_eq!(chunks[0].alternate_provider_ids, vec!["p2"]);
        let tokens = plan.parse_auth_tokens().unwrap();
        assert_eq!(tokens["p1"].token, "tok-1");
    }
}
