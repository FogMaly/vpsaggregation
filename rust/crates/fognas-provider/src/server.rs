//! Axum HTTP/1.1 + HTTP/2 router & native rustls TLS server for `fognas-provider`.

use std::fs::File;
use std::io::BufReader;
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use axum::body::Body;
use axum::extract::{DefaultBodyLimit, Path, Query, State};
use axum::http::{header, HeaderMap, HeaderValue, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::{delete, get, head, post, put};
use axum::{Json, Router};
use bytes::Bytes;
use fognas_proto::auth::{
    is_range_authorized, verify_transfer_token, verify_upload_token, TransferClaims,
    VerifyTransferScope,
};
use fognas_proto::hash::{normalize_blake3_hex, normalize_sha256_hash, DualHasher};
use fognas_proto::schema::{
    AssembleRequest, AssembleResponse, ProviderHealthResponse, RelayChunkPutResponse,
};
use futures_util::stream;
use percent_encoding::{utf8_percent_encode, NON_ALPHANUMERIC};
use serde::Deserialize;
use subtle::ConstantTimeEq;
use tokio::io::{AsyncReadExt, AsyncSeekExt};
use tokio::sync::Semaphore;

use crate::catalog::{assemble_chunks_single_pass, FileCatalog};
use crate::relay::{CutThroughRelayStore, DEFAULT_RELAY_TTL};

pub const MAX_UPLOAD_CHUNK_BYTES: usize = 64 * 1024 * 1024;

#[derive(Clone)]
pub struct ProviderState {
    pub catalog: Arc<FileCatalog>,
    pub relay: Arc<CutThroughRelayStore>,
    pub node_id: Option<String>,
    pub node_token: Option<String>,
    pub static_token: Option<String>,
    pub allow_unauthenticated: bool,
    pub health_instance: Option<String>,
    pub peer_http: reqwest::Client,
    pub concurrency_limit: Arc<Semaphore>,
    pub inventory_notify: Option<Arc<tokio::sync::Notify>>,
}

impl ProviderState {
    fn unix_now() -> i64 {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs() as i64)
            .unwrap_or(0)
    }

    fn bearer_token(headers: &HeaderMap) -> Option<&str> {
        let raw = headers.get(header::AUTHORIZATION)?.to_str().ok()?;
        let (scheme, token) = raw.split_once(' ')?;
        if !scheme.eq_ignore_ascii_case("bearer") || token.is_empty() || token != token.trim() {
            return None;
        }
        Some(token)
    }

    fn ct_eq(a: &str, b: &str) -> bool {
        let ab = a.as_bytes();
        let bb = b.as_bytes();
        ab.len() == bb.len() && bool::from(ab.ct_eq(bb))
    }

    fn authorize_metadata(&self, headers: &HeaderMap) -> bool {
        if self.allow_unauthenticated && self.static_token.is_none() && self.node_token.is_none() {
            return true;
        }
        let Some(supplied) = Self::bearer_token(headers) else {
            return false;
        };
        if let Some(st) = &self.static_token {
            if Self::ct_eq(supplied, st) {
                return true;
            }
        }
        if let Some(nt) = &self.node_token {
            if Self::ct_eq(supplied, nt) {
                return true;
            }
        }
        false
    }

    fn require_credential_present(&self, headers: &HeaderMap) -> Result<(), StatusCode> {
        let auth_configured = self.static_token.is_some() || self.node_token.is_some();
        if (auth_configured || !self.allow_unauthenticated) && Self::bearer_token(headers).is_none() {
            return Err(StatusCode::UNAUTHORIZED);
        }
        Ok(())
    }

    fn authorize_file_transfer(
        &self,
        headers: &HeaderMap,
        content_hash: &str,
    ) -> Result<Option<TransferClaims>, StatusCode> {
        if self.static_token.is_none() && self.node_token.is_none() {
            return if self.allow_unauthenticated {
                Ok(None)
            } else {
                Err(StatusCode::UNAUTHORIZED)
            };
        }
        let Some(supplied) = Self::bearer_token(headers) else {
            return Err(StatusCode::UNAUTHORIZED);
        };
        if let Some(st) = &self.static_token {
            if Self::ct_eq(supplied, st) {
                return Ok(None);
            }
        }
        let (Some(node_id), Some(node_token)) = (&self.node_id, &self.node_token) else {
            return Err(StatusCode::UNAUTHORIZED);
        };
        let plan_id = headers
            .get("x-vpsagg-plan-id")
            .and_then(|v| v.to_str().ok())
            .ok_or(StatusCode::UNAUTHORIZED)?;
        let consumer_id = headers
            .get("x-vpsagg-consumer-id")
            .and_then(|v| v.to_str().ok())
            .ok_or(StatusCode::UNAUTHORIZED)?;

        let claims = verify_transfer_token(
            supplied,
            node_token.as_bytes(),
            &VerifyTransferScope {
                provider_id: node_id,
                consumer_id,
                content_hash,
                plan_id,
                overlay_provider: None,
                provider_peer_id: None,
                consumer_peer_id: None,
                now_unix: Self::unix_now(),
            },
        )
        .map_err(|_| StatusCode::UNAUTHORIZED)?;
        // This provider has no Headscale LocalAPI identity to check Overlay peer IDs
        // against, so (like the Python token_tls_gateway listener without LocalAPI) it
        // only honours direct_https grants, whose peer IDs the verifier already binds
        // to this node and the requesting consumer.
        if claims.overlay_provider != "direct_https" {
            return Err(StatusCode::UNAUTHORIZED);
        }
        Ok(Some(claims))
    }

    fn authorize_upload(
        &self,
        headers: &HeaderMap,
        allowed_ops: &[&str],
        upload_id: Option<&str>,
        content_hash: Option<&str>,
    ) -> Result<Option<fognas_proto::auth::UploadClaims>, StatusCode> {
        if self.allow_unauthenticated && self.static_token.is_none() && self.node_token.is_none() {
            return Ok(None);
        }
        let Some(supplied) = Self::bearer_token(headers) else {
            return Err(StatusCode::UNAUTHORIZED);
        };
        if let Some(st) = &self.static_token {
            if Self::ct_eq(supplied, st) {
                return Ok(None);
            }
        }
        let (Some(node_id), Some(node_token)) = (&self.node_id, &self.node_token) else {
            return Err(StatusCode::UNAUTHORIZED);
        };
        let claims = verify_upload_token(
            supplied,
            node_token.as_bytes(),
            node_id,
            allowed_ops,
            upload_id,
            content_hash,
            Self::unix_now(),
        )
        .map_err(|_| StatusCode::UNAUTHORIZED)?;
        Ok(Some(claims))
    }
}

pub fn build_router(state: Arc<ProviderState>) -> Router {
    build_router_with_v1(state, true)
}

/// Relay-v2-only router (Phase 3 v1 retirement): every v1 `/agent/manifest`, `/agent/files/*`,
/// and `/agent/uploads/*` endpoint returns HTTP 410 Gone while `/agent/health` and
/// `/agent/v2/relay/*` stay active.
pub fn build_router_relay_v2_only(state: Arc<ProviderState>) -> Router {
    build_router_with_v1(state, false)
}

pub fn build_router_with_v1(state: Arc<ProviderState>, v1_enabled: bool) -> Router {
    let base = if v1_enabled {
        Router::new()
            .route("/agent/health", get(handle_health))
            // v1 Standard FogNAS Provider Endpoints
            .route("/agent/manifest", get(handle_manifest))
            .route("/agent/files/:content_hash", get(handle_file_get))
            .route("/agent/files/:content_hash", head(handle_file_head))
            .route(
                "/agent/uploads/:upload_id/chunks/:chunk_idx",
                put(handle_upload_chunk_put).get(handle_upload_chunk_get),
            )
            .route("/agent/uploads/:upload_id/assemble", post(handle_assemble))
            .route("/agent/uploads/:upload_id", delete(handle_cleanup_session))
            .route(
                "/agent/uploads/replicas/:content_hash",
                delete(handle_cleanup_replica),
            )
    } else {
        Router::new()
            .route("/agent/health", get(handle_health_relay_v2_only))
            .route("/agent/manifest", get(handle_v1_gone))
            .route("/agent/files/:content_hash", get(handle_v1_gone).head(handle_v1_gone))
            .route(
                "/agent/uploads/:upload_id/chunks/:chunk_idx",
                put(handle_v1_gone).get(handle_v1_gone),
            )
            .route("/agent/uploads/:upload_id/assemble", post(handle_v1_gone))
            .route("/agent/uploads/:upload_id", delete(handle_v1_gone))
            .route("/agent/uploads/replicas/:content_hash", delete(handle_v1_gone))
    };

    base
        // v2 Cut-Through Micro-Chunk Relay Endpoints
        .route(
            "/agent/v2/relay/:transfer_id/chunks/:chunk_idx",
            put(handle_relay_put)
                .get(handle_relay_get)
                .delete(handle_relay_delete_chunk),
        )
        .route(
            "/agent/v2/relay/:transfer_id",
            delete(handle_relay_delete_transfer),
        )
        .layer(DefaultBodyLimit::max(MAX_UPLOAD_CHUNK_BYTES + 1024 * 1024))
        .with_state(state)
}

async fn handle_v1_gone() -> impl IntoResponse {
    (
        StatusCode::GONE,
        Json(serde_json::json!({
            "error": "v1_retired",
            "detail": "provider v1 endpoints are disabled; use /agent/v2/relay/*"
        })),
    )
}

async fn handle_health(State(st): State<Arc<ProviderState>>) -> Json<ProviderHealthResponse> {
    let (ram_bytes, chunks_cached) = st.relay.stats();
    Json(ProviderHealthResponse {
        status: "ok".into(),
        upload_capable: true,
        engine: "fognas-provider-rs".into(),
        relay_v2: true,
        node_id: st.node_id.clone(),
        instance: st.health_instance.clone(),
        relay_ram_bytes: ram_bytes,
        relay_chunks_cached: chunks_cached,
    })
}

async fn handle_health_relay_v2_only(
    State(st): State<Arc<ProviderState>>,
) -> Json<ProviderHealthResponse> {
    let (ram_bytes, chunks_cached) = st.relay.stats();
    Json(ProviderHealthResponse {
        status: "ok".into(),
        upload_capable: false,
        engine: "fognas-provider-rs".into(),
        relay_v2: true,
        node_id: st.node_id.clone(),
        instance: st.health_instance.clone(),
        relay_ram_bytes: ram_bytes,
        relay_chunks_cached: chunks_cached,
    })
}

async fn handle_manifest(
    State(st): State<Arc<ProviderState>>,
    headers: HeaderMap,
) -> Result<impl IntoResponse, StatusCode> {
    if !st.authorize_metadata(&headers) {
        return Err(StatusCode::UNAUTHORIZED);
    }
    Ok(Json(st.catalog.manifests(st.node_id.as_deref())))
}

/// Parse RFC 7233 single byte range (`bytes=start-end`, `bytes=start-`, `bytes=-suffix`).
fn parse_byte_range(header_val: Option<&str>, size: u64) -> Result<(u64, u64, bool), StatusCode> {
    let Some(raw) = header_val else {
        return Ok((0, size.saturating_sub(1), false));
    };
    if size == 0 {
        return Err(StatusCode::RANGE_NOT_SATISFIABLE);
    }
    let (unit, spec) = raw
        .split_once('=')
        .ok_or(StatusCode::RANGE_NOT_SATISFIABLE)?;
    if !unit.trim().eq_ignore_ascii_case("bytes") || spec.contains(',') {
        return Err(StatusCode::RANGE_NOT_SATISFIABLE);
    }
    let (start_s, end_s) = spec
        .trim()
        .split_once('-')
        .ok_or(StatusCode::RANGE_NOT_SATISFIABLE)?;
    if start_s.is_empty() && end_s.is_empty() {
        return Err(StatusCode::RANGE_NOT_SATISFIABLE);
    }
    let (start, end) = if start_s.is_empty() {
        let suffix: u64 = end_s
            .parse()
            .map_err(|_| StatusCode::RANGE_NOT_SATISFIABLE)?;
        if suffix == 0 {
            return Err(StatusCode::RANGE_NOT_SATISFIABLE);
        }
        (size.saturating_sub(suffix), size - 1)
    } else {
        let s: u64 = start_s
            .parse()
            .map_err(|_| StatusCode::RANGE_NOT_SATISFIABLE)?;
        let e: u64 = if end_s.is_empty() {
            size - 1
        } else {
            end_s
                .parse()
                .map_err(|_| StatusCode::RANGE_NOT_SATISFIABLE)?
        };
        (s, e.min(size - 1))
    };
    if end < start || start >= size {
        return Err(StatusCode::RANGE_NOT_SATISFIABLE);
    }
    Ok((start, end, true))
}

async fn handle_file_head(
    State(st): State<Arc<ProviderState>>,
    Path(raw_hash): Path<String>,
    headers: HeaderMap,
) -> Result<Response, StatusCode> {
    let _permit = st
        .concurrency_limit
        .clone()
        .try_acquire_owned()
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
    // Like the Python provider, an uncredentialed request is 401 before any path parsing
    // (installers probe `/agent/files/probe` and expect 401).
    st.require_credential_present(&headers)?;
    let content_hash = normalize_sha256_hash(&raw_hash).map_err(|_| StatusCode::BAD_REQUEST)?;
    let claims = st.authorize_file_transfer(&headers, &content_hash)?;
    let record = st.catalog.get(&content_hash).ok_or(StatusCode::NOT_FOUND)?;
    let (start, end, partial) =
        parse_byte_range(headers.get(header::RANGE).and_then(|v| v.to_str().ok()), record.size_bytes)?;

    if let Some(ref c) = claims {
        if !is_range_authorized(c, start, end, partial, record.size_bytes) {
            return Err(StatusCode::FORBIDDEN);
        }
    }
    let content_len = if record.size_bytes == 0 {
        0
    } else {
        end - start + 1
    };
    let mut builder = Response::builder()
        .status(if partial {
            StatusCode::PARTIAL_CONTENT
        } else {
            StatusCode::OK
        })
        .header(header::ACCEPT_RANGES, "bytes")
        .header(header::CONTENT_TYPE, &record.mime_type)
        .header(header::CONTENT_LENGTH, content_len.to_string())
        .header(header::ETAG, format!("\"{}\"", record.content_hash))
        .header("x-fognas-blake3", &record.blake3_hash);
    if partial {
        builder = builder.header(
            header::CONTENT_RANGE,
            format!("bytes {start}-{end}/{}", record.size_bytes),
        );
    }
    Ok(builder.body(Body::empty()).unwrap())
}

async fn handle_file_get(
    State(st): State<Arc<ProviderState>>,
    Path(raw_hash): Path<String>,
    headers: HeaderMap,
) -> Result<Response, StatusCode> {
    let permit = st
        .concurrency_limit
        .clone()
        .try_acquire_owned()
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
    // Like the Python provider, an uncredentialed request is 401 before any path parsing
    // (installers probe `/agent/files/probe` and expect 401).
    st.require_credential_present(&headers)?;
    let content_hash = normalize_sha256_hash(&raw_hash).map_err(|_| StatusCode::BAD_REQUEST)?;
    let claims = st.authorize_file_transfer(&headers, &content_hash)?;
    let record = st.catalog.get(&content_hash).ok_or(StatusCode::NOT_FOUND)?;
    let (start, end, partial) =
        parse_byte_range(headers.get(header::RANGE).and_then(|v| v.to_str().ok()), record.size_bytes)?;

    if let Some(ref c) = claims {
        if !is_range_authorized(c, start, end, partial, record.size_bytes) {
            return Err(StatusCode::FORBIDDEN);
        }
    }

    let content_len = if record.size_bytes == 0 {
        0
    } else {
        end - start + 1
    };
    let encoded_name = utf8_percent_encode(&record.file_name, NON_ALPHANUMERIC).to_string();
    let disposition = format!("attachment; filename=\"download\"; filename*=UTF-8''{encoded_name}");
    let token_exp = claims.as_ref().map(|c| c.exp);

    let body = if content_len == 0 {
        Body::empty()
    } else {
        let mut fh = tokio::fs::File::open(&record.path)
            .await
            .map_err(|_| StatusCode::CONFLICT)?;
        fh.seek(std::io::SeekFrom::Start(start))
            .await
            .map_err(|_| StatusCode::INTERNAL_SERVER_ERROR)?;

        let byte_stream = stream::unfold(
            (fh, content_len, permit),
            move |(mut file, remaining, permit)| async move {
                if remaining == 0 {
                    return None;
                }
                if let Some(exp) = token_exp {
                    if ProviderState::unix_now() >= exp {
                        return Some((
                            Err(std::io::Error::new(
                                std::io::ErrorKind::PermissionDenied,
                                "transfer token expired mid-stream",
                            )),
                            (file, 0, permit),
                        ));
                    }
                }
                let want = remaining.min(256 * 1024) as usize;
                let mut buf = vec![0u8; want];
                match file.read(&mut buf).await {
                    Ok(0) => Some((
                        Err(std::io::Error::new(
                            std::io::ErrorKind::UnexpectedEof,
                            "short file read",
                        )),
                        (file, 0, permit),
                    )),
                    Ok(n) => {
                        buf.truncate(n);
                        Some((Ok(Bytes::from(buf)), (file, remaining - n as u64, permit)))
                    }
                    Err(e) => Some((Err(e), (file, 0, permit))),
                }
            },
        );
        Body::from_stream(byte_stream)
    };

    let mut builder = Response::builder()
        .status(if partial {
            StatusCode::PARTIAL_CONTENT
        } else {
            StatusCode::OK
        })
        .header(header::ACCEPT_RANGES, "bytes")
        .header(header::CONTENT_TYPE, &record.mime_type)
        .header(header::CONTENT_LENGTH, content_len.to_string())
        .header(header::CONTENT_DISPOSITION, disposition)
        .header("x-content-type-options", "nosniff")
        .header(header::ETAG, format!("\"{}\"", record.content_hash))
        .header("x-fognas-blake3", &record.blake3_hash);
    if partial {
        builder = builder.header(
            header::CONTENT_RANGE,
            format!("bytes {start}-{end}/{}", record.size_bytes),
        );
    }
    Ok(builder.body(body).unwrap())
}

fn is_valid_upload_id(id: &str) -> bool {
    id.len() == 24
        && id.starts_with("upl_")
        && id[4..].bytes().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

async fn handle_upload_chunk_put(
    State(st): State<Arc<ProviderState>>,
    Path((upload_id, chunk_idx)): Path<(String, u32)>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<impl IntoResponse, StatusCode> {
    let _permit = st
        .concurrency_limit
        .clone()
        .try_acquire_owned()
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
    if !is_valid_upload_id(&upload_id) {
        return Err(StatusCode::NOT_FOUND);
    }
    let grant = st.authorize_upload(&headers, &["chunk_put"], Some(&upload_id), None)?;
    if let Some(ref g) = grant {
        if g.size_bytes > 0 {
            let valid_lane = g.chunk_size > 0
                && g.chunk_size <= MAX_UPLOAD_CHUNK_BYTES as u64
                && g.lane_count > 0
                && g.lane_count <= 8
                && (chunk_idx % g.lane_count) == g.lane_index
                && (chunk_idx as u64) * g.chunk_size < g.size_bytes;
            if !valid_lane {
                return Err(StatusCode::FORBIDDEN);
            }
            let expected_len = g
                .chunk_size
                .min(g.size_bytes - (chunk_idx as u64) * g.chunk_size);
            if body.len() as u64 != expected_len {
                return Err(StatusCode::UNPROCESSABLE_ENTITY);
            }
        }
    }

    let digest = DualHasher::hash_bytes(&body);
    if let Some(exp) = headers.get("x-chunk-sha256").and_then(|v| v.to_str().ok()) {
        let norm = normalize_sha256_hash(exp).map_err(|_| StatusCode::UNPROCESSABLE_ENTITY)?;
        if digest.sha256_prefixed != norm {
            return Err(StatusCode::UNPROCESSABLE_ENTITY);
        }
    }
    if let Some(exp_b3) = headers.get("x-fognas-blake3").and_then(|v| v.to_str().ok()) {
        let norm = normalize_blake3_hex(exp_b3).map_err(|_| StatusCode::UNPROCESSABLE_ENTITY)?;
        if digest.blake3_hex != norm {
            return Err(StatusCode::UNPROCESSABLE_ENTITY);
        }
    }

    let chunks_dir = st.catalog.uploads_root().join(&upload_id).join("chunks");
    tokio::fs::create_dir_all(&chunks_dir)
        .await
        .map_err(|_| StatusCode::INTERNAL_SERVER_ERROR)?;
    let dest = chunks_dir.join(format!("{chunk_idx}.part"));
    let tmp = chunks_dir.join(format!(
        "{chunk_idx}.tmp.{}",
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0)
    ));
    tokio::fs::write(&tmp, &body)
        .await
        .map_err(|_| StatusCode::INTERNAL_SERVER_ERROR)?;
    tokio::fs::rename(&tmp, &dest)
        .await
        .map_err(|_| StatusCode::INTERNAL_SERVER_ERROR)?;

    Ok(Json(serde_json::json!({
        "upload_id": upload_id,
        "chunk_index": chunk_idx,
        "bytes_written": body.len(),
        "chunk_sha256": digest.sha256_prefixed,
        "chunk_blake3": digest.blake3_hex,
    })))
}

async fn handle_upload_chunk_get(
    State(st): State<Arc<ProviderState>>,
    Path((upload_id, chunk_idx)): Path<(String, u32)>,
    headers: HeaderMap,
) -> Result<Response, StatusCode> {
    let _permit = st
        .concurrency_limit
        .clone()
        .try_acquire_owned()
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
    if !is_valid_upload_id(&upload_id) {
        return Err(StatusCode::NOT_FOUND);
    }
    st.authorize_upload(&headers, &["chunk_get"], Some(&upload_id), None)?;
    let path = st
        .catalog
        .uploads_root()
        .join(&upload_id)
        .join("chunks")
        .join(format!("{chunk_idx}.part"));
    let bytes = tokio::fs::read(&path)
        .await
        .map_err(|_| StatusCode::NOT_FOUND)?;
    Ok(Response::builder()
        .status(StatusCode::OK)
        .header(header::CONTENT_TYPE, "application/octet-stream")
        .header(header::CONTENT_LENGTH, bytes.len().to_string())
        .body(Body::from(bytes))
        .unwrap())
}

async fn handle_assemble(
    State(st): State<Arc<ProviderState>>,
    Path(upload_id): Path<String>,
    headers: HeaderMap,
    Json(req): Json<AssembleRequest>,
) -> Result<Json<AssembleResponse>, StatusCode> {
    let _permit = st
        .concurrency_limit
        .clone()
        .try_acquire_owned()
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
    if !is_valid_upload_id(&upload_id) {
        return Err(StatusCode::NOT_FOUND);
    }
    let norm_hash = normalize_sha256_hash(&req.content_hash)
        .map_err(|_| StatusCode::UNPROCESSABLE_ENTITY)?;
    st.authorize_upload(&headers, &["assemble"], Some(&upload_id), Some(&norm_hash))?;
    if req.size_bytes == 0 || req.total_chunks == 0 || req.chunk_size == 0 {
        return Err(StatusCode::UNPROCESSABLE_ENTITY);
    }

    let chunks_dir = st.catalog.uploads_root().join(&upload_id).join("chunks");
    tokio::fs::create_dir_all(&chunks_dir)
        .await
        .map_err(|_| StatusCode::INTERNAL_SERVER_ERROR)?;

    let mut chunk_paths = Vec::with_capacity(req.total_chunks as usize);
    let mut local_count = 0u32;
    let mut peer_count = 0u32;

    for idx in 0..req.total_chunks {
        let cpath = chunks_dir.join(format!("{idx}.part"));
        if cpath.is_file() {
            local_count += 1;
            chunk_paths.push(cpath);
            continue;
        }
        let src = req
            .chunk_sources
            .get(&idx.to_string())
            .ok_or(StatusCode::CONFLICT)?;
        let resp = st
            .peer_http
            .get(&src.url)
            .bearer_auth(&src.token)
            .send()
            .await
            .map_err(|_| StatusCode::BAD_GATEWAY)?;
        if !resp.status().is_success() {
            return Err(StatusCode::BAD_GATEWAY);
        }
        let bytes = resp.bytes().await.map_err(|_| StatusCode::BAD_GATEWAY)?;
        tokio::fs::write(&cpath, &bytes)
            .await
            .map_err(|_| StatusCode::INTERNAL_SERVER_ERROR)?;
        peer_count += 1;
        chunk_paths.push(cpath);
    }

    let replicas_root = st.catalog.replicas_root();
    let expected_hash = norm_hash.clone();
    let expected_size = req.size_bytes;
    let (final_path, sha_prefixed, b3_hex, cat_chunk_size, cat_hashes) =
        tokio::task::spawn_blocking(move || {
            assemble_chunks_single_pass(&chunk_paths, &replicas_root, &expected_hash, expected_size)
        })
        .await
        .map_err(|_| StatusCode::INTERNAL_SERVER_ERROR)?
        .map_err(|_| StatusCode::UNPROCESSABLE_ENTITY)?;

    st.catalog
        .register_replica_precomputed(
            final_path,
            sha_prefixed.clone(),
            b3_hex,
            req.file_name.clone(),
            req.size_bytes,
            cat_chunk_size,
            cat_hashes,
        )
        .map_err(|_| StatusCode::INTERNAL_SERVER_ERROR)?;

    let _ = tokio::fs::remove_dir_all(st.catalog.uploads_root().join(&upload_id)).await;

    if let Some(notify) = &st.inventory_notify {
        notify.notify_one();
    }

    Ok(Json(AssembleResponse {
        upload_id,
        content_hash: sha_prefixed,
        file_name: req.file_name,
        size_bytes: req.size_bytes,
        local_chunks: local_count,
        peer_chunks: peer_count,
    }))
}

async fn handle_cleanup_session(
    State(st): State<Arc<ProviderState>>,
    Path(upload_id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<serde_json::Value>, StatusCode> {
    if !is_valid_upload_id(&upload_id) {
        return Err(StatusCode::NOT_FOUND);
    }
    st.authorize_upload(&headers, &["cleanup"], Some(&upload_id), None)?;
    let dir = st.catalog.uploads_root().join(&upload_id);
    let removed = dir.exists() && tokio::fs::remove_dir_all(&dir).await.is_ok();
    Ok(Json(serde_json::json!({ "ok": true, "removed": removed })))
}

async fn handle_cleanup_replica(
    State(st): State<Arc<ProviderState>>,
    Path(raw_hash): Path<String>,
    headers: HeaderMap,
) -> Result<Json<serde_json::Value>, StatusCode> {
    let norm = normalize_sha256_hash(&raw_hash).map_err(|_| StatusCode::BAD_REQUEST)?;
    st.authorize_upload(&headers, &["cleanup"], None, Some(&norm))?;
    let removed = st.catalog.remove_replica(&norm);
    Ok(Json(serde_json::json!({ "ok": true, "removed": removed })))
}

// ---------- v2 Cut-Through Micro-Chunk Relay Handlers ----------

#[derive(Deserialize)]
struct RelayGetQuery {
    #[serde(default)]
    wait_ms: u64,
}

async fn handle_relay_put(
    State(st): State<Arc<ProviderState>>,
    Path((transfer_id, chunk_idx)): Path<(String, u32)>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<RelayChunkPutResponse>, StatusCode> {
    let _permit = st
        .concurrency_limit
        .clone()
        .try_acquire_owned()
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
    st.authorize_upload(
        &headers,
        &["relay_put", "chunk_put"],
        Some(&transfer_id),
        None,
    )?;

    let expected_sha = headers.get("x-chunk-sha256").and_then(|v| v.to_str().ok());
    let expected_b3 = headers
        .get("x-fognas-blake3")
        .and_then(|v| v.to_str().ok());
    let ttl_secs = headers
        .get("x-relay-ttl-seconds")
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.parse::<u64>().ok())
        .map(Duration::from_secs)
        .unwrap_or(DEFAULT_RELAY_TTL);

    let out = st
        .relay
        .put_chunk(&transfer_id, chunk_idx, body, expected_sha, expected_b3, ttl_secs)
        .await
        .map_err(|e| match e {
            crate::relay::RelayError::InvalidId => StatusCode::BAD_REQUEST,
            crate::relay::RelayError::IntegrityMismatch(_) => StatusCode::UNPROCESSABLE_ENTITY,
            crate::relay::RelayError::SpillFull => StatusCode::INSUFFICIENT_STORAGE,
            _ => StatusCode::INTERNAL_SERVER_ERROR,
        })?;

    Ok(Json(RelayChunkPutResponse {
        transfer_id,
        chunk_index: chunk_idx,
        bytes_written: out.bytes_written,
        sha256: out.sha256_prefixed,
        blake3: out.blake3_hex,
        storage_tier: out.storage_tier.to_string(),
    }))
}

async fn handle_relay_get(
    State(st): State<Arc<ProviderState>>,
    Path((transfer_id, chunk_idx)): Path<(String, u32)>,
    Query(query): Query<RelayGetQuery>,
    headers: HeaderMap,
) -> Result<Response, StatusCode> {
    let _permit = st
        .concurrency_limit
        .clone()
        .try_acquire_owned()
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
    st.authorize_upload(
        &headers,
        &["relay_get", "chunk_get"],
        Some(&transfer_id),
        None,
    )?;

    let out = st
        .relay
        .get_chunk_or_wait(&transfer_id, chunk_idx, query.wait_ms)
        .await
        .map_err(|e| match e {
            crate::relay::RelayError::NotFound => StatusCode::NOT_FOUND,
            crate::relay::RelayError::InvalidId => StatusCode::BAD_REQUEST,
            _ => StatusCode::INTERNAL_SERVER_ERROR,
        })?;

    let mut resp = Response::builder()
        .status(StatusCode::OK)
        .header(header::CONTENT_TYPE, "application/octet-stream")
        .header(header::CONTENT_LENGTH, out.bytes.len().to_string())
        .body(Body::from(out.bytes))
        .unwrap();
    if let Ok(v) = HeaderValue::from_str(&out.sha256_prefixed) {
        resp.headers_mut().insert("x-chunk-sha256", v);
    }
    if let Ok(v) = HeaderValue::from_str(&out.blake3_hex) {
        resp.headers_mut().insert("x-fognas-blake3", v);
    }
    Ok(resp)
}

async fn handle_relay_delete_chunk(
    State(st): State<Arc<ProviderState>>,
    Path((transfer_id, chunk_idx)): Path<(String, u32)>,
    headers: HeaderMap,
) -> Result<Json<serde_json::Value>, StatusCode> {
    st.authorize_upload(
        &headers,
        &["relay_ack", "cleanup"],
        Some(&transfer_id),
        None,
    )?;
    let removed = st.relay.evict_chunk(&transfer_id, chunk_idx);
    Ok(Json(serde_json::json!({ "ok": true, "removed": removed })))
}

async fn handle_relay_delete_transfer(
    State(st): State<Arc<ProviderState>>,
    Path(transfer_id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<serde_json::Value>, StatusCode> {
    st.authorize_upload(
        &headers,
        &["relay_ack", "cleanup"],
        Some(&transfer_id),
        None,
    )?;
    let removed = st.relay.evict_transfer(&transfer_id);
    Ok(Json(serde_json::json!({ "ok": true, "removed_chunks": removed })))
}

/// Load a rustls ServerConfig from PEM cert chain + private key (supporting HTTP/2 + HTTP/1.1 ALPN).
pub fn load_tls_config(
    cert_path: &PathBuf,
    key_path: &PathBuf,
) -> anyhow::Result<Arc<rustls::ServerConfig>> {
    let cert_file = File::open(cert_path)?;
    let mut cert_reader = BufReader::new(cert_file);
    let certs = rustls_pemfile::certs(&mut cert_reader).collect::<Result<Vec<_>, _>>()?;
    if certs.is_empty() {
        anyhow::bail!("no TLS certificates found in {}", cert_path.display());
    }
    let key_file = File::open(key_path)?;
    let mut key_reader = BufReader::new(key_file);
    let key = rustls_pemfile::private_key(&mut key_reader)?
        .ok_or_else(|| anyhow::anyhow!("no TLS private key found in {}", key_path.display()))?;

    let mut cfg = rustls::ServerConfig::builder()
        .with_no_client_auth()
        .with_single_cert(certs, key)?;
    cfg.alpn_protocols = vec![b"h2".to_vec(), b"http/1.1".to_vec()];
    Ok(Arc::new(cfg))
}

/// Serve the axum router over plain TCP or native rustls TLS (single-process, HTTP/1.1 + HTTP/2!).
pub async fn serve_listener(
    addr: SocketAddr,
    router: Router,
    tls_config: Option<Arc<rustls::ServerConfig>>,
) -> anyhow::Result<()> {
    let listener = tokio::net::TcpListener::bind(addr).await?;
    tracing::info!(%addr, tls = tls_config.is_some(), "fognas-provider listening");

    if let Some(tls_cfg) = tls_config {
        let acceptor = tokio_rustls::TlsAcceptor::from(tls_cfg);
        loop {
            let (tcp_stream, peer_addr) = listener.accept().await?;
            let _ = tcp_stream.set_nodelay(true);
            let acceptor = acceptor.clone();
            let app = router.clone();
            tokio::spawn(async move {
                match acceptor.accept(tcp_stream).await {
                    Ok(tls_stream) => {
                        let io = hyper_util::rt::TokioIo::new(tls_stream);
                        let svc = hyper::service::service_fn(move |req| {
                            let mut app = app.clone();
                            async move {
                                tower_service_call(&mut app, req).await
                            }
                        });
                        let builder =
                            hyper_util::server::conn::auto::Builder::new(hyper_util::rt::TokioExecutor::new());
                        if let Err(err) = builder.serve_connection(io, svc).await {
                            tracing::debug!(%peer_addr, error = %err, "tls connection closed");
                        }
                    }
                    Err(err) => {
                        tracing::debug!(%peer_addr, error = %err, "tls handshake failed");
                    }
                }
            });
        }
    } else {
        axum::serve(listener, router).await?;
        Ok(())
    }
}

async fn tower_service_call(
    router: &mut Router,
    req: hyper::Request<hyper::body::Incoming>,
) -> Result<Response, std::convert::Infallible> {
    use tower::ServiceExt;
    let mapped = req.map(Body::new);
    Ok(router.clone().oneshot(mapped).await.unwrap())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;
    use fognas_proto::auth::{
        issue_transfer_token, issue_upload_token, TransferTokenParams, UploadTokenParams,
    };

    async fn spawn_test_provider(
        root: PathBuf,
        node_id: &str,
        node_token: &str,
    ) -> (String, Arc<ProviderState>) {
        let catalog = Arc::new(FileCatalog::new(root.clone()).unwrap());
        let relay = Arc::new(CutThroughRelayStore::new(
            root.join(".fognas_relay"),
            4 * 1024 * 1024,
        ));
        let state = Arc::new(ProviderState {
            catalog,
            relay,
            node_id: Some(node_id.into()),
            node_token: Some(node_token.into()),
            static_token: None,
            allow_unauthenticated: false,
            health_instance: Some("test-inst".into()),
            peer_http: reqwest::Client::new(),
            concurrency_limit: Arc::new(Semaphore::new(32)),
            inventory_notify: None,
        });
        let router = build_router(Arc::clone(&state));
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(listener, router).await.unwrap();
        });
        (format!("http://{addr}"), state)
    }

    #[tokio::test]
    async fn v1_upload_assemble_and_authenticated_range_serve() {
        let tmp = tempfile::tempdir().unwrap();
        let node_id = "fs-jp-test-1";
        let node_token = "super-secret-provider-key";
        let (base, state) = spawn_test_provider(tmp.path().to_path_buf(), node_id, node_token).await;

        let chunk0 = vec![0x41u8; 256 * 1024];
        let chunk1 = vec![0x42u8; 128 * 1024];
        let mut full = Vec::new();
        full.extend_from_slice(&chunk0);
        full.extend_from_slice(&chunk1);
        let full_digest = DualHasher::hash_bytes(&full);
        let upload_id = "upl_0123456789abcdef0123";
        let now = ProviderState::unix_now();

        let put_tok = issue_upload_token(
            node_token.as_bytes(),
            &UploadTokenParams {
                provider_id: node_id,
                op: "chunk_put",
                upload_id,
                content_hash: &full_digest.sha256_prefixed,
                size_bytes: full.len() as u64,
                chunk_size: chunk0.len() as u64,
                lane_index: 0,
                lane_count: 1,
                ttl_seconds: 600,
                now_unix: now,
            },
        )
        .unwrap();

        let client = reqwest::Client::new();
        for (idx, data) in [(0u32, &chunk0), (1u32, &chunk1)] {
            let d = DualHasher::hash_bytes(data);
            let resp = client
                .put(format!("{base}/agent/uploads/{upload_id}/chunks/{idx}"))
                .bearer_auth(&put_tok)
                .header("x-chunk-sha256", &d.sha256_prefixed)
                .header("x-fognas-blake3", &d.blake3_hex)
                .body(data.clone())
                .send()
                .await
                .unwrap();
            assert_eq!(resp.status(), StatusCode::OK);
        }

        let asm_tok = issue_upload_token(
            node_token.as_bytes(),
            &UploadTokenParams {
                provider_id: node_id,
                op: "assemble",
                upload_id,
                content_hash: &full_digest.sha256_prefixed,
                size_bytes: full.len() as u64,
                chunk_size: chunk0.len() as u64,
                lane_index: 0,
                lane_count: 1,
                ttl_seconds: 600,
                now_unix: now,
            },
        )
        .unwrap();

        let asm_resp = client
            .post(format!("{base}/agent/uploads/{upload_id}/assemble"))
            .bearer_auth(&asm_tok)
            .json(&AssembleRequest {
                content_hash: full_digest.sha256_prefixed.clone(),
                file_name: "movie-4k.mp4".into(),
                size_bytes: full.len() as u64,
                chunk_size: chunk0.len() as u64,
                total_chunks: 2,
                chunk_sources: HashMap::new(),
            })
            .send()
            .await
            .unwrap();
        assert_eq!(asm_resp.status(), StatusCode::OK);

        // Catalog must preserve human filename!
        assert_eq!(
            state.catalog.get(&full_digest.sha256_prefixed).unwrap().file_name,
            "movie-4k.mp4"
        );

        // Download authorized sub-range [0..262143] with v2 transfer token
        let xfer_tok = issue_transfer_token(
            node_token.as_bytes(),
            &TransferTokenParams {
                provider_id: node_id,
                consumer_id: "fs-cn-synology-sa6400",
                content_hash: &full_digest.sha256_prefixed,
                plan_id: "plan_99",
                overlay_provider: "direct_https",
                provider_peer_id: node_id,
                consumer_peer_id: "fs-cn-synology-sa6400",
                now_unix: now,
                ttl_seconds: 60,
                range_start: 0,
                range_length: chunk0.len() as u64,
            },
        )
        .unwrap();

        let ok_resp = client
            .get(format!("{base}/agent/files/{}", full_digest.sha256_prefixed))
            .bearer_auth(&xfer_tok)
            .header("x-vpsagg-plan-id", "plan_99")
            .header("x-vpsagg-consumer-id", "fs-cn-synology-sa6400")
            .header(header::RANGE, format!("bytes=0-{}", chunk0.len() - 1))
            .send()
            .await
            .unwrap();
        assert_eq!(ok_resp.status(), StatusCode::PARTIAL_CONTENT);
        assert_eq!(ok_resp.bytes().await.unwrap().as_ref(), chunk0.as_slice());

        // Requesting beyond authorized range must be rejected with 403 Forbidden
        let forbidden = client
            .get(format!("{base}/agent/files/{}", full_digest.sha256_prefixed))
            .bearer_auth(&xfer_tok)
            .header("x-vpsagg-plan-id", "plan_99")
            .header("x-vpsagg-consumer-id", "fs-cn-synology-sa6400")
            .header(header::RANGE, format!("bytes=0-{}", full.len() - 1))
            .send()
            .await
            .unwrap();
        assert_eq!(forbidden.status(), StatusCode::FORBIDDEN);

        // A validly signed Headscale grant must be refused: this provider cannot
        // check Overlay peer identity, so it only honours direct_https grants.
        let headscale_tok = issue_transfer_token(
            node_token.as_bytes(),
            &TransferTokenParams {
                provider_id: node_id,
                consumer_id: "fs-cn-synology-sa6400",
                content_hash: &full_digest.sha256_prefixed,
                plan_id: "plan_99",
                overlay_provider: "headscale",
                provider_peer_id: "101",
                consumer_peer_id: "202",
                now_unix: now,
                ttl_seconds: 60,
                range_start: 0,
                range_length: chunk0.len() as u64,
            },
        )
        .unwrap();
        let overlay_resp = client
            .get(format!("{base}/agent/files/{}", full_digest.sha256_prefixed))
            .bearer_auth(&headscale_tok)
            .header("x-vpsagg-plan-id", "plan_99")
            .header("x-vpsagg-consumer-id", "fs-cn-synology-sa6400")
            .header(header::RANGE, format!("bytes=0-{}", chunk0.len() - 1))
            .send()
            .await
            .unwrap();
        assert_eq!(overlay_resp.status(), StatusCode::UNAUTHORIZED);

        // Installer health probe: no credentials -> 401 even for a non-hash path
        let probe = client.get(format!("{base}/agent/files/probe")).send().await.unwrap();
        assert_eq!(probe.status(), StatusCode::UNAUTHORIZED);
        let probe_head = client.head(format!("{base}/agent/files/probe")).send().await.unwrap();
        assert_eq!(probe_head.status(), StatusCode::UNAUTHORIZED);
    }

    #[tokio::test]
    async fn v2_cut_through_relay_wakes_waiting_consumer_live_and_evicts_ram() {
        let tmp = tempfile::tempdir().unwrap();
        let node_id = "fs-sg-relay-1";
        let node_token = "relay-secret-key";
        let (base, state) = spawn_test_provider(tmp.path().to_path_buf(), node_id, node_token).await;
        let now = ProviderState::unix_now();
        let transfer_id = "tx_live_pipe_01";
        let payload = vec![0x5Eu8; 512 * 1024];
        let digest = DualHasher::hash_bytes(&payload);

        let put_tok = issue_upload_token(
            node_token.as_bytes(),
            &UploadTokenParams {
                provider_id: node_id,
                op: "relay_put",
                upload_id: transfer_id,
                content_hash: "",
                size_bytes: 0,
                chunk_size: 0,
                lane_index: 0,
                lane_count: 0,
                ttl_seconds: 600,
                now_unix: now,
            },
        )
        .unwrap();
        let get_tok = issue_upload_token(
            node_token.as_bytes(),
            &UploadTokenParams {
                provider_id: node_id,
                op: "relay_get",
                upload_id: transfer_id,
                content_hash: "",
                size_bytes: 0,
                chunk_size: 0,
                lane_index: 0,
                lane_count: 0,
                ttl_seconds: 600,
                now_unix: now,
            },
        )
        .unwrap();
        let ack_tok = issue_upload_token(
            node_token.as_bytes(),
            &UploadTokenParams {
                provider_id: node_id,
                op: "relay_ack",
                upload_id: transfer_id,
                content_hash: "",
                size_bytes: 0,
                chunk_size: 0,
                lane_index: 0,
                lane_count: 0,
                ttl_seconds: 600,
                now_unix: now,
            },
        )
        .unwrap();

        let client = reqwest::Client::new();
        let base_get = base.clone();
        let client_get = client.clone();

        // 1. Consumer starts long-polling BEFORE uploader has pushed chunk 0!
        let consumer_task = tokio::spawn(async move {
            let resp = client_get
                .get(format!("{base_get}/agent/v2/relay/{transfer_id}/chunks/0?wait_ms=5000"))
                .bearer_auth(&get_tok)
                .send()
                .await
                .unwrap();
            assert_eq!(resp.status(), StatusCode::OK);
            resp.bytes().await.unwrap()
        });

        // 2. Uploader pushes chunk 0 after 60ms delay
        tokio::time::sleep(Duration::from_millis(60)).await;
        let put_resp = client
            .put(format!("{base}/agent/v2/relay/{transfer_id}/chunks/0"))
            .bearer_auth(&put_tok)
            .header("x-chunk-sha256", &digest.sha256_prefixed)
            .header("x-fognas-blake3", &digest.blake3_hex)
            .body(payload.clone())
            .send()
            .await
            .unwrap();
        assert_eq!(put_resp.status(), StatusCode::OK);
        let put_json: RelayChunkPutResponse = put_resp.json().await.unwrap();
        assert_eq!(put_json.storage_tier, "ram");

        // 3. Consumer wakes immediately and gets exact bytes
        let got = consumer_task.await.unwrap();
        assert_eq!(got.as_ref(), payload.as_slice());
        assert_eq!(state.relay.stats().0, payload.len() as u64);

        // 4. Consumer acknowledges eviction -> RAM freed back to 0 immediately
        let del_resp = client
            .delete(format!("{base}/agent/v2/relay/{transfer_id}/chunks/0"))
            .bearer_auth(&ack_tok)
            .send()
            .await
            .unwrap();
        assert_eq!(del_resp.status(), StatusCode::OK);
        assert_eq!(state.relay.stats(), (0, 0));
    }

    #[tokio::test]
    async fn v1_disabled_returns_410_and_keeps_relay_v2_live() {
        let tmp = tempfile::tempdir().unwrap();
        let node_id = "fs-hk-v2only-1";
        let node_token = "v2-only-secret";
        let catalog = Arc::new(FileCatalog::new(tmp.path().to_path_buf()).unwrap());
        let relay = Arc::new(CutThroughRelayStore::new(
            tmp.path().join(".fognas_relay"),
            4 * 1024 * 1024,
        ));
        let state = Arc::new(ProviderState {
            catalog,
            relay,
            node_id: Some(node_id.into()),
            node_token: Some(node_token.into()),
            static_token: None,
            allow_unauthenticated: false,
            health_instance: Some("v2-only".into()),
            peer_http: reqwest::Client::new(),
            concurrency_limit: Arc::new(Semaphore::new(16)),
            inventory_notify: None,
        });
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(listener, build_router_relay_v2_only(state))
                .await
                .unwrap();
        });
        let base = format!("http://{addr}");
        let client = reqwest::Client::new();

        // /agent/health stays 200 with relay_v2=true, upload_capable=false
        let health: ProviderHealthResponse = client
            .get(format!("{base}/agent/health"))
            .send()
            .await
            .unwrap()
            .json()
            .await
            .unwrap();
        assert!(health.relay_v2);
        assert!(!health.upload_capable);

        // Every v1 route returns 410 Gone
        assert_eq!(client.get(format!("{base}/agent/manifest")).send().await.unwrap().status(), StatusCode::GONE);
        assert_eq!(client.get(format!("{base}/agent/files/sha256:{}", "a".repeat(64))).send().await.unwrap().status(), StatusCode::GONE);
        assert_eq!(client.put(format!("{base}/agent/uploads/upl_0123456789abcdef0123/chunks/0")).send().await.unwrap().status(), StatusCode::GONE);
        assert_eq!(client.post(format!("{base}/agent/uploads/upl_0123456789abcdef0123/assemble")).send().await.unwrap().status(), StatusCode::GONE);

        // /agent/v2/relay/* still works end-to-end
        let now = ProviderState::unix_now();
        let tid = "tx_v2only_check";
        let payload = b"hello relay v2 only".to_vec();
        let digest = DualHasher::hash_bytes(&payload);
        let put_tok = issue_upload_token(
            node_token.as_bytes(),
            &UploadTokenParams {
                provider_id: node_id,
                op: "relay_put",
                upload_id: tid,
                content_hash: "",
                size_bytes: 0,
                chunk_size: 0,
                lane_index: 0,
                lane_count: 0,
                ttl_seconds: 600,
                now_unix: now,
            },
        )
        .unwrap();
        let put_resp = client
            .put(format!("{base}/agent/v2/relay/{tid}/chunks/0"))
            .bearer_auth(&put_tok)
            .header("x-chunk-sha256", &digest.sha256_prefixed)
            .header("x-fognas-blake3", &digest.blake3_hex)
            .body(payload)
            .send()
            .await
            .unwrap();
        assert_eq!(put_resp.status(), StatusCode::OK);
    }
}
