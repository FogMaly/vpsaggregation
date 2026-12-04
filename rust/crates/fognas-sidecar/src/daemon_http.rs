//! Full `fognasd`-compatible loopback HTTP + SSE + Range Media server backed by `DesktopRuntime`.
//!
//! Matches `desktop/src/daemon/server.ts` routes 1:1 so either Electron or Tauri v2 can talk
//! directly to pure Rust with zero Node.js daemon process.

use std::convert::Infallible;
use std::sync::Arc;
use std::time::Duration;

use axum::body::Body;
use axum::extract::{Query, State};
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::sse::{Event, KeepAlive, Sse};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use bytes::Bytes;
use futures_util::stream::{self, Stream};
use serde::Deserialize;
use serde_json::{json, Value};
use subtle::ConstantTimeEq;
use tokio::io::{AsyncReadExt, AsyncSeekExt};

use crate::runtime::DesktopRuntime;

#[derive(Clone)]
pub struct DaemonHttpState {
    pub runtime: Arc<DesktopRuntime>,
    pub auth_token: String,
}

impl DaemonHttpState {
    fn authorize(&self, headers: &HeaderMap) -> Result<(), (StatusCode, Json<Value>)> {
        let supplied = headers
            .get(header::AUTHORIZATION)
            .and_then(|v| v.to_str().ok())
            .and_then(|s| s.strip_prefix("Bearer "))
            .map(str::trim)
            .unwrap_or("");
        let a = supplied.as_bytes();
        let b = self.auth_token.as_bytes();
        if a.len() == b.len() && bool::from(a.ct_eq(b)) {
            Ok(())
        } else {
            Err((
                StatusCode::UNAUTHORIZED,
                Json(json!({ "error": "Unauthorized daemon request" })),
            ))
        }
    }
}

fn bad_req(err: impl ToString) -> (StatusCode, Json<Value>) {
    (StatusCode::BAD_REQUEST, Json(json!({ "error": err.to_string() })))
}

#[derive(Debug, Deserialize)]
struct MediaQuery {
    token: Option<String>,
}

pub fn build_desktop_daemon_router(runtime: Arc<DesktopRuntime>, auth_token: String) -> Router {
    let state = Arc::new(DaemonHttpState {
        runtime,
        auth_token,
    });
    Router::new()
        .route("/health", get(handle_health))
        .route("/api/files/media", get(handle_media_get).head(handle_media_head))
        .route("/api/state", get(handle_state))
        .route("/api/events", get(handle_events_sse))
        .route("/api/poll", post(handle_poll))
        .route("/api/heartbeat", post(handle_heartbeat))
        .route("/api/pause", post(handle_pause))
        .route("/api/settings", post(handle_settings))
        .route("/api/onboard/bundle", post(handle_onboard_bundle))
        .route("/api/onboard/account", post(handle_onboard_account))
        .route("/api/nas/browse", post(handle_nas_browse))
        .route("/api/workspace/sync", post(handle_workspace_sync))
        .route("/api/workspace/dispatch", post(handle_workspace_dispatch))
        .route("/api/drive/catalog", post(handle_drive_catalog))
        .route("/api/drive/organize", post(handle_drive_organize))
        .route("/api/drive/vault/setup", post(handle_vault_setup))
        .route("/api/drive/vault/verify", post(handle_vault_verify))
        .route("/api/backup/rules", post(handle_backup_add))
        .route("/api/backup/rules/update", post(handle_backup_update))
        .route("/api/backup/rules/delete", post(handle_backup_delete))
        .route("/api/backup/rules/scan", post(handle_backup_scan))
        .route("/api/uploads/plan-bundles", post(handle_plan_bundles))
        .route("/api/uploads/start", post(handle_uploads_start))
        .route("/api/transfers/cancel", post(handle_transfer_cancel))
        .route("/api/files/preview-info", post(handle_preview_info))
        .route("/api/external-nodes/readiness", get(handle_readiness))
        .with_state(state)
}

async fn handle_health(State(st): State<Arc<DaemonHttpState>>) -> Json<Value> {
    Json(st.runtime.get_health())
}

fn parse_range_header(raw: Option<&str>, total: u64) -> Result<(u64, u64, bool), StatusCode> {
    let Some(h) = raw else {
        return Ok((0, total.saturating_sub(1), false));
    };
    let Some(spec) = h.trim().strip_prefix("bytes=") else {
        return Ok((0, total.saturating_sub(1), false));
    };
    if total == 0 {
        return Err(StatusCode::RANGE_NOT_SATISFIABLE);
    }
    let first = spec.split(',').next().unwrap_or("").trim();
    let Some((s_str, e_str)) = first.split_once('-') else {
        return Err(StatusCode::RANGE_NOT_SATISFIABLE);
    };
    let (start, end) = if s_str.is_empty() {
        let suffix: u64 = e_str.parse().map_err(|_| StatusCode::RANGE_NOT_SATISFIABLE)?;
        (total.saturating_sub(suffix), total - 1)
    } else {
        let s: u64 = s_str.parse().map_err(|_| StatusCode::RANGE_NOT_SATISFIABLE)?;
        let e: u64 = if e_str.is_empty() {
            total - 1
        } else {
            e_str.parse().map_err(|_| StatusCode::RANGE_NOT_SATISFIABLE)?
        };
        (s, e.min(total - 1))
    };
    if start > end || end >= total {
        return Err(StatusCode::RANGE_NOT_SATISFIABLE);
    }
    Ok((start, end, true))
}

async fn handle_media_head(
    State(st): State<Arc<DaemonHttpState>>,
    Query(q): Query<MediaQuery>,
    headers: HeaderMap,
) -> Response {
    serve_media(st, q, headers, true).await
}

async fn handle_media_get(
    State(st): State<Arc<DaemonHttpState>>,
    Query(q): Query<MediaQuery>,
    headers: HeaderMap,
) -> Response {
    serve_media(st, q, headers, false).await
}

async fn serve_media(
    st: Arc<DaemonHttpState>,
    q: MediaQuery,
    headers: HeaderMap,
    head_only: bool,
) -> Response {
    let tok = q.token.unwrap_or_default();
    let Some((file_path, mime, total)) = st.runtime.resolve_preview_media_token(&tok) else {
        return (
            StatusCode::FORBIDDEN,
            Json(json!({ "error": "Invalid or expired media preview token" })),
        )
            .into_response();
    };
    let range_hdr = headers.get(header::RANGE).and_then(|v| v.to_str().ok());
    let Ok((start, end, partial)) = parse_range_header(range_hdr, total) else {
        return Response::builder()
            .status(StatusCode::RANGE_NOT_SATISFIABLE)
            .header(header::CONTENT_RANGE, format!("bytes */{total}"))
            .body(Body::empty())
            .unwrap();
    };
    let len = if total == 0 { 0 } else { end - start + 1 };
    let mut b = Response::builder()
        .status(if partial {
            StatusCode::PARTIAL_CONTENT
        } else {
            StatusCode::OK
        })
        .header(header::CONTENT_TYPE, mime)
        .header(header::ACCEPT_RANGES, "bytes")
        .header(header::CONTENT_LENGTH, len.to_string())
        .header(header::CACHE_CONTROL, "private, no-store")
        .header("x-content-type-options", "nosniff");
    if partial {
        b = b.header(header::CONTENT_RANGE, format!("bytes {start}-{end}/{total}"));
    }
    if head_only || len == 0 {
        return b.body(Body::empty()).unwrap();
    }
    let Ok(mut fh) = tokio::fs::File::open(&file_path).await else {
        return StatusCode::NOT_FOUND.into_response();
    };
    if fh.seek(std::io::SeekFrom::Start(start)).await.is_err() {
        return StatusCode::INTERNAL_SERVER_ERROR.into_response();
    }
    let s = stream::unfold((fh, len), |(mut file, remaining)| async move {
        if remaining == 0 {
            return None;
        }
        let want = remaining.min(256 * 1024) as usize;
        let mut buf = vec![0u8; want];
        match file.read(&mut buf).await {
            Ok(0) => None,
            Ok(n) => {
                buf.truncate(n);
                Some((Ok::<Bytes, std::io::Error>(Bytes::from(buf)), (file, remaining - n as u64)))
            }
            Err(e) => Some((Err(e), (file, 0))),
        }
    });
    b.body(Body::from_stream(s)).unwrap()
}

async fn handle_state(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    Ok(Json(st.runtime.get_full_state()))
}

async fn handle_events_sse(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
) -> Result<Sse<impl Stream<Item = Result<Event, Infallible>>>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    let initial = st.runtime.get_full_state();
    let rx = st.runtime.events.subscribe();

    let first = stream::once(async move {
        Ok::<Event, Infallible>(
            Event::default()
                .event("snapshot")
                .data(serde_json::to_string(&initial).unwrap_or_else(|_| "{}".into())),
        )
    });

    let live = stream::unfold(rx, |mut rx| async move {
        loop {
            match rx.recv().await {
                Ok(ev) => {
                    let data = serde_json::to_string(&ev.payload).unwrap_or_else(|_| "{}".into());
                    let sse = Event::default().event(ev.event_type).data(data);
                    return Some((Ok::<Event, Infallible>(sse), rx));
                }
                Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => continue,
                Err(tokio::sync::broadcast::error::RecvError::Closed) => return None,
            }
        }
    });

    Ok(Sse::new(futures_util::stream::StreamExt::chain(first, live))
        .keep_alive(KeepAlive::new().interval(Duration::from_secs(20)).text("keepalive")))
}

async fn handle_poll(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    st.runtime.poll_once().await.map(Json).map_err(bad_req)
}

async fn handle_heartbeat(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    st.runtime.send_heartbeat().await.map(Json).map_err(bad_req)
}

async fn handle_pause(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    let paused = body.get("paused").and_then(Value::as_bool).unwrap_or(false);
    Ok(Json(st.runtime.set_paused(paused)))
}

async fn handle_settings(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    st.runtime.update_settings(body).map(Json).map_err(bad_req)
}

async fn handle_onboard_bundle(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    st.runtime.onboard_bundle(body).await.map(Json).map_err(bad_req)
}

async fn handle_onboard_account(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    st.runtime.onboard_account(body).await.map(Json).map_err(bad_req)
}

async fn handle_nas_browse(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    let p = body.get("path").and_then(Value::as_str).unwrap_or("");
    st.runtime.browse_nas(p).await.map(Json).map_err(bad_req)
}

async fn handle_workspace_sync(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    st.runtime.sync_workspace().await.map(Json).map_err(bad_req)
}

async fn handle_workspace_dispatch(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<(StatusCode, Json<Value>), (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    let ch = body
        .get("contentHash")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| bad_req("contentHash is required"))?;
    let target = body.get("targetNodeId").and_then(Value::as_str);
    let res = st
        .runtime
        .dispatch_transfer(ch, target)
        .await
        .map_err(bad_req)?;
    Ok((StatusCode::CREATED, Json(res)))
}

async fn handle_drive_catalog(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    st.runtime
        .update_drive_catalog(body)
        .map(Json)
        .map_err(bad_req)
}

async fn handle_drive_organize(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    let force = body.get("force").and_then(Value::as_bool).unwrap_or(true);
    st.runtime
        .auto_organize_drive(force)
        .map(Json)
        .map_err(bad_req)
}

async fn handle_vault_setup(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    let pass = body.get("passcode").and_then(Value::as_str).unwrap_or("");
    let cur = body.get("currentPasscode").and_then(Value::as_str);
    st.runtime
        .setup_vault_passcode(pass, cur)
        .map(Json)
        .map_err(bad_req)
}

async fn handle_vault_verify(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    let pass = body.get("passcode").and_then(Value::as_str).unwrap_or("");
    st.runtime
        .verify_vault_passcode(pass)
        .map(Json)
        .map_err(|e| (StatusCode::FORBIDDEN, Json(json!({ "error": e.to_string() }))))
}

async fn handle_backup_add(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<(StatusCode, Json<Value>), (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    let res = st.runtime.add_backup_rule(body).map_err(bad_req)?;
    Ok((StatusCode::CREATED, Json(res)))
}

async fn handle_backup_update(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    let id = body
        .get("id")
        .and_then(Value::as_str)
        .ok_or_else(|| bad_req("id is required"))?;
    let patch = body.get("patch").cloned().unwrap_or_else(|| json!({}));
    st.runtime
        .update_backup_rule(id, patch)
        .map(Json)
        .map_err(bad_req)
}

async fn handle_backup_delete(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    let id = body
        .get("id")
        .and_then(Value::as_str)
        .ok_or_else(|| bad_req("id is required"))?;
    st.runtime.delete_backup_rule(id).map(Json).map_err(bad_req)
}

async fn handle_backup_scan(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    let id = body
        .get("id")
        .and_then(Value::as_str)
        .ok_or_else(|| bad_req("id is required"))?;
    let dry = body.get("dryRun").and_then(Value::as_bool).unwrap_or(false);
    st.runtime
        .scan_backup_rule(id, dry)
        .map(Json)
        .map_err(bad_req)
}

async fn handle_plan_bundles(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    let paths: Vec<String> = body
        .get("filePaths")
        .and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .filter_map(|v| v.as_str().map(ToOwned::to_owned))
                .collect()
        })
        .unwrap_or_default();
    let preview = st.runtime.plan_upload_bundles(&paths).map_err(bad_req)?;
    Ok(Json(serde_json::to_value(preview).unwrap_or_default()))
}

async fn handle_uploads_start(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<(StatusCode, Json<Value>), (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    let res = st.runtime.start_uploads(body).map_err(bad_req)?;
    Ok((StatusCode::ACCEPTED, Json(res)))
}

async fn handle_transfer_cancel(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    let plan_id = body.get("planId").and_then(Value::as_str).unwrap_or("");
    let ok = st.runtime.cancel_transfer(plan_id);
    Ok(Json(json!({ "ok": ok })))
}

async fn handle_preview_info(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    let ch = body.get("contentHash").and_then(Value::as_str).unwrap_or("");
    Ok(Json(st.runtime.get_local_preview_info(ch)))
}

async fn handle_readiness(
    State(st): State<Arc<DaemonHttpState>>,
    headers: HeaderMap,
) -> Result<Json<Value>, (StatusCode, Json<Value>)> {
    st.authorize(&headers)?;
    Ok(Json(st.runtime.get_external_nodes_readiness().await))
}
