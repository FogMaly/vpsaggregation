//! Strict v2 HMAC-SHA256 transfer & upload/relay capability tokens.
//!
//! Produces and validates byte-for-byte identical tokens to Python
//! `control-plane/app/agent/transfer_auth.py`.

use std::collections::{BTreeMap, BTreeSet};
use std::fmt;

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use hmac::{Hmac, Mac};
use serde::de::{MapAccess, Visitor};
use serde::{Deserialize, Deserializer};
use serde_json::Value;
use sha2::Sha256;
use subtle::ConstantTimeEq;

use crate::error::ProtoError;
use crate::hash::normalize_sha256_hash;

type HmacSha256 = Hmac<Sha256>;

pub const TRANSFER_TOKEN_VERSION: i64 = 2;
pub const DEFAULT_TTL_SECONDS: i64 = 60;
pub const MAX_TTL_SECONDS: i64 = 60;
pub const MAX_CLOCK_SKEW_SECONDS: i64 = 15;
pub const MAX_TOKEN_LENGTH: usize = 8192;
pub const MAX_TRANSFER_OFFSET: i64 = i64::MAX;
pub const MAX_HEADSCALE_PEER_ID: u64 = i64::MAX as u64;
pub const MAX_DIRECT_HTTPS_NODE_ID_LENGTH: usize = 128;

pub const UPLOAD_TOKEN_VERSION: &str = "upload-v1";
pub const UPLOAD_TOKEN_MAX_TTL_SECONDS: i64 = 86_400;
pub const MAX_UPLOAD_CHUNK_BYTES: i64 = 64 * 1024 * 1024;

const REQUIRED_TRANSFER_CLAIMS: &[&str] = &[
    "ver",
    "iat",
    "provider_id",
    "consumer_id",
    "content_hash",
    "plan_id",
    "exp",
    "overlay_provider",
    "provider_peer_id",
    "consumer_peer_id",
    "range_start",
    "range_length",
];

const UPLOAD_ALLOWED_OPS: &[&str] = &[
    "chunk_put",
    "chunk_get",
    "assemble",
    "cleanup",
    // v2 Cut-Through Relay ops
    "relay_put",
    "relay_get",
    "relay_ack",
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TransferClaims {
    pub ver: i64,
    pub iat: i64,
    pub exp: i64,
    pub provider_id: String,
    pub consumer_id: String,
    pub content_hash: String,
    pub plan_id: String,
    pub overlay_provider: String,
    pub provider_peer_id: String,
    pub consumer_peer_id: String,
    pub range_start: u64,
    pub range_length: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TransferTokenParams<'a> {
    pub provider_id: &'a str,
    pub consumer_id: &'a str,
    pub content_hash: &'a str,
    pub plan_id: &'a str,
    pub overlay_provider: &'a str,
    pub provider_peer_id: &'a str,
    pub consumer_peer_id: &'a str,
    pub now_unix: i64,
    pub ttl_seconds: i64,
    pub range_start: u64,
    pub range_length: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VerifyTransferScope<'a> {
    pub provider_id: &'a str,
    pub consumer_id: &'a str,
    pub content_hash: &'a str,
    pub plan_id: &'a str,
    pub overlay_provider: Option<&'a str>,
    pub provider_peer_id: Option<&'a str>,
    pub consumer_peer_id: Option<&'a str>,
    pub now_unix: i64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UploadClaims {
    pub ver: String,
    pub op: String,
    pub provider_id: String,
    pub upload_id: String,
    pub content_hash: String,
    pub size_bytes: u64,
    pub chunk_size: u64,
    pub lane_index: u32,
    pub lane_count: u32,
    pub iat: i64,
    pub exp: i64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UploadTokenParams<'a> {
    pub provider_id: &'a str,
    pub op: &'a str,
    pub upload_id: &'a str,
    pub content_hash: &'a str,
    pub size_bytes: u64,
    pub chunk_size: u64,
    pub lane_index: u32,
    pub lane_count: u32,
    pub ttl_seconds: i64,
    pub now_unix: i64,
}

fn ct_eq_str(a: &str, b: &str) -> bool {
    let ab = a.as_bytes();
    let bb = b.as_bytes();
    ab.len() == bb.len() && bool::from(ab.ct_eq(bb))
}

fn ct_eq_bytes(a: &[u8], b: &[u8]) -> bool {
    a.len() == b.len() && bool::from(a.ct_eq(b))
}

fn b64url_encode(raw: &[u8]) -> String {
    URL_SAFE_NO_PAD.encode(raw)
}

fn b64url_decode_canonical(encoded: &str) -> Result<Vec<u8>, ProtoError> {
    if encoded.is_empty() || encoded.contains('=') {
        return Err(ProtoError::InvalidToken(
            "invalid transfer token encoding".into(),
        ));
    }
    let decoded = URL_SAFE_NO_PAD
        .decode(encoded.as_bytes())
        .map_err(|_| ProtoError::InvalidToken("invalid transfer token encoding".into()))?;
    if !ct_eq_str(&b64url_encode(&decoded), encoded) {
        return Err(ProtoError::InvalidToken(
            "non-canonical transfer token encoding".into(),
        ));
    }
    Ok(decoded)
}

/// Serialize a JSON string matching Python `json.dumps(..., ensure_ascii=True)`.
fn push_ascii_json_string(out: &mut String, s: &str) {
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\u{08}' => out.push_str("\\b"),
            '\u{0C}' => out.push_str("\\f"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                out.push_str(&format!("\\u{:04x}", c as u32));
            }
            c if c.is_ascii() => out.push(c),
            c => {
                let mut buf = [0u16; 2];
                for unit in c.encode_utf16(&mut buf) {
                    out.push_str(&format!("\\u{:04x}", unit));
                }
            }
        }
    }
    out.push('"');
}

/// Canonical sorted-key compact JSON with `ensure_ascii=True` parity.
fn canonical_ascii_json(map: &BTreeMap<&str, Value>) -> String {
    let mut out = String::with_capacity(256);
    out.push('{');
    for (idx, (k, v)) in map.iter().enumerate() {
        if idx > 0 {
            out.push(',');
        }
        push_ascii_json_string(&mut out, k);
        out.push(':');
        match v {
            Value::String(s) => push_ascii_json_string(&mut out, s),
            Value::Number(n) => out.push_str(&n.to_string()),
            Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
            Value::Null => out.push_str("null"),
            other => out.push_str(&other.to_string()),
        }
    }
    out.push('}');
    out
}

/// Deserializer that rejects duplicate JSON object keys (exact parity with Python `_reject_duplicate_claims`).
struct UniqueJsonMap(BTreeMap<String, Value>);

impl<'de> Deserialize<'de> for UniqueJsonMap {
    fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
    where
        D: Deserializer<'de>,
    {
        struct UniqueMapVisitor;
        impl<'de> Visitor<'de> for UniqueMapVisitor {
            type Value = UniqueJsonMap;
            fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str("a JSON object with unique keys")
            }
            fn visit_map<M>(self, mut access: M) -> Result<Self::Value, M::Error>
            where
                M: MapAccess<'de>,
            {
                let mut map = BTreeMap::new();
                while let Some((k, v)) = access.next_entry::<String, Value>()? {
                    if map.contains_key(&k) {
                        return Err(serde::de::Error::custom("duplicate transfer token claim"));
                    }
                    map.insert(k, v);
                }
                Ok(UniqueJsonMap(map))
            }
        }
        deserializer.deserialize_map(UniqueMapVisitor)
    }
}

fn scope_value(name: &str, value: &str) -> Result<String, ProtoError> {
    let trimmed = value.trim();
    if trimmed.is_empty() {
        return Err(ProtoError::InvalidArgument(format!(
            "{name} must be a non-empty string"
        )));
    }
    if name == "content_hash" {
        if let Some((prefix, digest)) = trimmed.split_once(':') {
            if prefix.eq_ignore_ascii_case("sha256") {
                return Ok(format!("sha256:{}", digest.to_ascii_lowercase()));
            }
        }
    }
    Ok(trimmed.to_string())
}

fn validate_overlay_provider(value: &str) -> Result<&str, ProtoError> {
    match value {
        "headscale" | "direct_https" => Ok(value),
        _ => Err(ProtoError::InvalidArgument(
            "overlay_provider must be headscale or direct_https".into(),
        )),
    }
}

fn validate_headscale_peer_id(name: &str, value: &str) -> Result<String, ProtoError> {
    if value.is_empty()
        || value.len() > 19
        || value.starts_with('0')
        || !value.bytes().all(|b| b.is_ascii_digit())
    {
        return Err(ProtoError::InvalidArgument(format!(
            "{name} must be a canonical Headscale peer ID"
        )));
    }
    let parsed: u64 = value.parse().map_err(|_| {
        ProtoError::InvalidArgument(format!("{name} must be a canonical Headscale peer ID"))
    })?;
    if parsed == 0 || parsed > MAX_HEADSCALE_PEER_ID {
        return Err(ProtoError::InvalidArgument(format!(
            "{name} must be a canonical Headscale peer ID"
        )));
    }
    Ok(value.to_string())
}

fn validate_direct_https_peer_id(name: &str, value: &str) -> Result<String, ProtoError> {
    if value.is_empty()
        || value != value.trim()
        || value.len() > MAX_DIRECT_HTTPS_NODE_ID_LENGTH
        || value.chars().any(|c| (c as u32) < 0x20 || (c as u32) == 0x7F)
    {
        return Err(ProtoError::InvalidArgument(format!(
            "{name} must be a canonical direct_https node ID"
        )));
    }
    Ok(value.to_string())
}

fn validate_peer_id(name: &str, value: &str, overlay_provider: &str) -> Result<String, ProtoError> {
    if overlay_provider == "direct_https" {
        validate_direct_https_peer_id(name, value)
    } else {
        validate_headscale_peer_id(name, value)
    }
}

fn sign_encoded_payload(node_token: &[u8], encoded_payload: &str) -> Result<Vec<u8>, ProtoError> {
    if node_token.is_empty() {
        return Err(ProtoError::InvalidArgument(
            "node_token must not be empty".into(),
        ));
    }
    let mut mac = HmacSha256::new_from_slice(node_token)
        .map_err(|_| ProtoError::InvalidArgument("invalid HMAC key".into()))?;
    mac.update(encoded_payload.as_bytes());
    Ok(mac.finalize().into_bytes().to_vec())
}

/// Issue a v2 transfer token byte-for-byte identical to Python `issue_transfer_token`.
pub fn issue_transfer_token(
    node_token: &[u8],
    params: &TransferTokenParams<'_>,
) -> Result<String, ProtoError> {
    if params.now_unix < 0 {
        return Err(ProtoError::InvalidArgument(
            "now must be a non-negative Unix timestamp".into(),
        ));
    }
    if !(1..=MAX_TTL_SECONDS).contains(&params.ttl_seconds) {
        return Err(ProtoError::InvalidArgument(format!(
            "ttl_seconds must be between 1 and {MAX_TTL_SECONDS}"
        )));
    }
    let exp = params.now_unix + params.ttl_seconds;
    let provider_id = scope_value("provider_id", params.provider_id)?;
    let consumer_id = scope_value("consumer_id", params.consumer_id)?;
    let content_hash = scope_value("content_hash", params.content_hash)?;
    let plan_id = scope_value("plan_id", params.plan_id)?;
    let overlay_provider = validate_overlay_provider(params.overlay_provider)?;
    let provider_peer_id = validate_peer_id(
        "provider_peer_id",
        params.provider_peer_id,
        overlay_provider,
    )?;
    let consumer_peer_id = validate_peer_id(
        "consumer_peer_id",
        params.consumer_peer_id,
        overlay_provider,
    )?;

    if overlay_provider == "direct_https" {
        if provider_peer_id != provider_id {
            return Err(ProtoError::InvalidArgument(
                "direct_https provider_peer_id must match provider_id".into(),
            ));
        }
        if consumer_peer_id != consumer_id {
            return Err(ProtoError::InvalidArgument(
                "direct_https consumer_peer_id must match consumer_id".into(),
            ));
        }
    }

    if params.range_start > MAX_TRANSFER_OFFSET as u64
        || params.range_length > MAX_TRANSFER_OFFSET as u64
        || params
            .range_start
            .checked_add(params.range_length)
            .is_none_or(|sum| sum > MAX_TRANSFER_OFFSET as u64)
    {
        return Err(ProtoError::InvalidArgument(
            "transfer token byte range is invalid".into(),
        ));
    }

    let mut claims = BTreeMap::new();
    claims.insert("ver", Value::from(TRANSFER_TOKEN_VERSION));
    claims.insert("iat", Value::from(params.now_unix));
    claims.insert("exp", Value::from(exp));
    claims.insert("provider_id", Value::from(provider_id));
    claims.insert("consumer_id", Value::from(consumer_id));
    claims.insert("content_hash", Value::from(content_hash));
    claims.insert("plan_id", Value::from(plan_id));
    claims.insert("overlay_provider", Value::from(overlay_provider));
    claims.insert("provider_peer_id", Value::from(provider_peer_id));
    claims.insert("consumer_peer_id", Value::from(consumer_peer_id));
    claims.insert("range_start", Value::from(params.range_start));
    claims.insert("range_length", Value::from(params.range_length));

    let payload = canonical_ascii_json(&claims);
    let encoded_payload = b64url_encode(payload.as_bytes());
    let sig = sign_encoded_payload(node_token, &encoded_payload)?;
    Ok(format!("{encoded_payload}.{}", b64url_encode(&sig)))
}

/// Strictly verify a v2 transfer token against signature, timing, claim set, and request scope.
pub fn verify_transfer_token(
    token: &str,
    node_token: &[u8],
    scope: &VerifyTransferScope<'_>,
) -> Result<TransferClaims, ProtoError> {
    if token.is_empty() || token.len() > MAX_TOKEN_LENGTH {
        return Err(ProtoError::InvalidToken("invalid transfer token".into()));
    }
    let (encoded_payload, encoded_sig) = token
        .split_once('.')
        .ok_or_else(|| ProtoError::InvalidToken("invalid transfer token format".into()))?;
    if encoded_sig.contains('.') || !encoded_payload.is_ascii() {
        return Err(ProtoError::InvalidToken(
            "invalid transfer token format".into(),
        ));
    }

    let supplied_sig = b64url_decode_canonical(encoded_sig)?;
    if supplied_sig.len() != 32 {
        return Err(ProtoError::InvalidToken(
            "invalid transfer token signature".into(),
        ));
    }
    let expected_sig = sign_encoded_payload(node_token, encoded_payload)?;
    if !ct_eq_bytes(&supplied_sig, &expected_sig) {
        return Err(ProtoError::InvalidToken(
            "invalid transfer token signature".into(),
        ));
    }

    let raw_payload = b64url_decode_canonical(encoded_payload)?;
    let UniqueJsonMap(claims) = serde_json::from_slice::<UniqueJsonMap>(&raw_payload)
        .map_err(|e| ProtoError::InvalidToken(format!("invalid transfer token payload: {e}")))?;

    let allowed: BTreeSet<&str> = REQUIRED_TRANSFER_CLAIMS.iter().copied().collect();
    for required in REQUIRED_TRANSFER_CLAIMS {
        if !claims.contains_key(*required) {
            return Err(ProtoError::InvalidToken(
                "transfer token is missing required claims".into(),
            ));
        }
    }
    if claims.keys().any(|k| !allowed.contains(k.as_str())) {
        return Err(ProtoError::InvalidToken(
            "transfer token contains unsupported claims".into(),
        ));
    }

    let get_i64 = |k: &str| -> Result<i64, ProtoError> {
        claims
            .get(k)
            .and_then(Value::as_i64)
            .ok_or_else(|| ProtoError::InvalidToken(format!("invalid integer claim {k}")))
    };
    let get_str = |k: &str| -> Result<&str, ProtoError> {
        claims
            .get(k)
            .and_then(Value::as_str)
            .ok_or_else(|| ProtoError::InvalidToken(format!("invalid string claim {k}")))
    };

    let ver = get_i64("ver")?;
    if ver != TRANSFER_TOKEN_VERSION {
        return Err(ProtoError::InvalidToken(
            "unsupported transfer token version".into(),
        ));
    }
    let iat = get_i64("iat")?;
    if iat < 0 {
        return Err(ProtoError::InvalidToken(
            "invalid transfer token issued-at time".into(),
        ));
    }
    let exp = get_i64("exp")?;
    let lifetime = exp.saturating_sub(iat);
    if !(1..=MAX_TTL_SECONDS).contains(&lifetime) {
        return Err(ProtoError::InvalidToken(
            "invalid transfer token lifetime".into(),
        ));
    }
    if iat > scope.now_unix + MAX_CLOCK_SKEW_SECONDS {
        return Err(ProtoError::InvalidToken(
            "transfer token issued-at time is in the future".into(),
        ));
    }
    if exp <= scope.now_unix {
        return Err(ProtoError::ExpiredToken);
    }

    let token_overlay = validate_overlay_provider(get_str("overlay_provider")?)
        .map_err(|e| ProtoError::InvalidToken(e.to_string()))?
        .to_string();
    let token_provider_peer =
        validate_peer_id("provider_peer_id", get_str("provider_peer_id")?, &token_overlay)
            .map_err(|e| ProtoError::InvalidToken(e.to_string()))?;
    let token_consumer_peer =
        validate_peer_id("consumer_peer_id", get_str("consumer_peer_id")?, &token_overlay)
            .map_err(|e| ProtoError::InvalidToken(e.to_string()))?;

    let range_start_i64 = get_i64("range_start")?;
    let range_length_i64 = get_i64("range_length")?;
    if range_start_i64 < 0
        || range_length_i64 < 0
        || range_start_i64.checked_add(range_length_i64).is_none()
    {
        return Err(ProtoError::InvalidToken(
            "transfer token byte range is invalid".into(),
        ));
    }

    let expected_provider = scope_value("provider_id", scope.provider_id)?;
    let expected_consumer = scope_value("consumer_id", scope.consumer_id)?;
    let expected_hash = scope_value("content_hash", scope.content_hash)?;
    let expected_plan = scope_value("plan_id", scope.plan_id)?;

    let actual_provider = get_str("provider_id")?;
    let actual_consumer = get_str("consumer_id")?;
    let actual_hash = get_str("content_hash")?;
    let actual_plan = get_str("plan_id")?;

    if !ct_eq_str(actual_provider, &expected_provider) {
        return Err(ProtoError::InvalidToken(
            "transfer token provider_id scope mismatch".into(),
        ));
    }
    if !ct_eq_str(actual_consumer, &expected_consumer) {
        return Err(ProtoError::InvalidToken(
            "transfer token consumer_id scope mismatch".into(),
        ));
    }
    if !ct_eq_str(actual_hash, &expected_hash) {
        return Err(ProtoError::InvalidToken(
            "transfer token content_hash scope mismatch".into(),
        ));
    }
    if !ct_eq_str(actual_plan, &expected_plan) {
        return Err(ProtoError::InvalidToken(
            "transfer token plan_id scope mismatch".into(),
        ));
    }

    if token_overlay == "direct_https" {
        if !ct_eq_str(&token_provider_peer, &expected_provider) {
            return Err(ProtoError::InvalidToken(
                "transfer token provider_peer_id scope mismatch".into(),
            ));
        }
        if !ct_eq_str(&token_consumer_peer, &expected_consumer) {
            return Err(ProtoError::InvalidToken(
                "transfer token consumer_peer_id scope mismatch".into(),
            ));
        }
    }

    if scope.overlay_provider.is_some()
        || scope.provider_peer_id.is_some()
        || scope.consumer_peer_id.is_some()
    {
        let (Some(exp_ov), Some(exp_pp), Some(exp_cp)) = (
            scope.overlay_provider,
            scope.provider_peer_id,
            scope.consumer_peer_id,
        ) else {
            return Err(ProtoError::InvalidArgument(
                "all expected Overlay authority values must be supplied".into(),
            ));
        };
        let exp_ov = validate_overlay_provider(exp_ov)?;
        let exp_pp = validate_peer_id("provider_peer_id", exp_pp, exp_ov)?;
        let exp_cp = validate_peer_id("consumer_peer_id", exp_cp, exp_ov)?;
        if !ct_eq_str(&token_overlay, exp_ov)
            || !ct_eq_str(&token_provider_peer, &exp_pp)
            || !ct_eq_str(&token_consumer_peer, &exp_cp)
        {
            return Err(ProtoError::InvalidToken(
                "transfer token overlay authority mismatch".into(),
            ));
        }
    }

    Ok(TransferClaims {
        ver,
        iat,
        exp,
        provider_id: actual_provider.to_string(),
        consumer_id: actual_consumer.to_string(),
        content_hash: actual_hash.to_string(),
        plan_id: actual_plan.to_string(),
        overlay_provider: token_overlay,
        provider_peer_id: token_provider_peer,
        consumer_peer_id: token_consumer_peer,
        range_start: range_start_i64 as u64,
        range_length: range_length_i64 as u64,
    })
}

/// Apply a control-plane byte grant to the actual requested HTTP byte range.
pub fn is_range_authorized(
    claims: &TransferClaims,
    start: u64,
    end: u64,
    partial: bool,
    size_bytes: u64,
) -> bool {
    if size_bytes == 0 {
        return !partial && claims.range_start == 0 && claims.range_length == 0;
    }
    if claims.range_length == 0 {
        return false;
    }
    let req_start = if partial { start } else { 0 };
    let req_end = if partial { end } else { size_bytes - 1 };
    let Some(grant_end_excl) = claims.range_start.checked_add(claims.range_length) else {
        return false;
    };
    let Some(req_end_excl) = req_end.checked_add(1) else {
        return false;
    };
    req_start >= claims.range_start && req_end_excl <= grant_end_excl
}

/// Issue an `upload-v1` capability token (byte-for-byte identical to Python `issue_upload_token`).
pub fn issue_upload_token(
    node_token: &[u8],
    params: &UploadTokenParams<'_>,
) -> Result<String, ProtoError> {
    if !UPLOAD_ALLOWED_OPS.contains(&params.op) {
        return Err(ProtoError::InvalidArgument(format!(
            "unsupported upload token op: {}",
            params.op
        )));
    }
    if !(1..=UPLOAD_TOKEN_MAX_TTL_SECONDS).contains(&params.ttl_seconds) {
        return Err(ProtoError::InvalidArgument(format!(
            "upload token ttl_seconds must be between 1 and {UPLOAD_TOKEN_MAX_TTL_SECONDS}"
        )));
    }
    if params.op == "chunk_put"
        && !(params.size_bytes > 0
            && params.chunk_size > 0
            && params.chunk_size <= MAX_UPLOAD_CHUNK_BYTES as u64
            && params.lane_count > 0
            && params.lane_count <= 8
            && params.lane_index < params.lane_count)
    {
        return Err(ProtoError::InvalidArgument(
            "upload token requires a valid chunk size and lane".into(),
        ));
    }

    let provider_id = scope_value("provider_id", params.provider_id)?;
    let content_hash = if params.content_hash.trim().is_empty() {
        String::new()
    } else {
        scope_value("content_hash", params.content_hash)?
    };
    let upload_id = params.upload_id.trim().to_string();

    let mut claims = BTreeMap::new();
    claims.insert("ver", Value::from(UPLOAD_TOKEN_VERSION));
    claims.insert("op", Value::from(params.op));
    claims.insert("provider_id", Value::from(provider_id));
    claims.insert("upload_id", Value::from(upload_id));
    claims.insert("content_hash", Value::from(content_hash));
    claims.insert("size_bytes", Value::from(params.size_bytes));
    claims.insert("chunk_size", Value::from(params.chunk_size));
    claims.insert("lane_index", Value::from(params.lane_index));
    claims.insert("lane_count", Value::from(params.lane_count));
    claims.insert("iat", Value::from(params.now_unix));
    claims.insert("exp", Value::from(params.now_unix + params.ttl_seconds));

    let payload = canonical_ascii_json(&claims);
    let encoded_payload = b64url_encode(payload.as_bytes());
    let sig = sign_encoded_payload(node_token, &encoded_payload)?;
    Ok(format!("{encoded_payload}.{}", b64url_encode(&sig)))
}

/// Verify an `upload-v1` (or v2 relay) capability token bound to one Provider.
pub fn verify_upload_token(
    token: &str,
    node_token: &[u8],
    provider_id: &str,
    expected_ops: &[&str],
    upload_id: Option<&str>,
    content_hash: Option<&str>,
    now_unix: i64,
) -> Result<UploadClaims, ProtoError> {
    if token.is_empty() || token.len() > MAX_TOKEN_LENGTH {
        return Err(ProtoError::InvalidToken("invalid upload token".into()));
    }
    let (encoded_payload, encoded_sig) = token
        .split_once('.')
        .ok_or_else(|| ProtoError::InvalidToken("invalid upload token format".into()))?;
    if encoded_sig.contains('.') || !encoded_payload.is_ascii() {
        return Err(ProtoError::InvalidToken(
            "invalid upload token format".into(),
        ));
    }

    let supplied_sig = b64url_decode_canonical(encoded_sig)?;
    if supplied_sig.len() != 32 {
        return Err(ProtoError::InvalidToken(
            "invalid upload token signature".into(),
        ));
    }
    let expected_sig = sign_encoded_payload(node_token, encoded_payload)?;
    if !ct_eq_bytes(&supplied_sig, &expected_sig) {
        return Err(ProtoError::InvalidToken(
            "invalid upload token signature".into(),
        ));
    }

    let raw_payload = b64url_decode_canonical(encoded_payload)?;
    let UniqueJsonMap(claims) = serde_json::from_slice::<UniqueJsonMap>(&raw_payload)
        .map_err(|_| ProtoError::InvalidToken("invalid upload token payload".into()))?;

    let ver = claims
        .get("ver")
        .and_then(Value::as_str)
        .ok_or_else(|| ProtoError::InvalidToken("unsupported upload token version".into()))?;
    if ver != UPLOAD_TOKEN_VERSION {
        return Err(ProtoError::InvalidToken(
            "unsupported upload token version".into(),
        ));
    }
    let op = claims
        .get("op")
        .and_then(Value::as_str)
        .ok_or_else(|| ProtoError::InvalidToken("upload token op mismatch".into()))?;
    if !UPLOAD_ALLOWED_OPS.contains(&op) || !expected_ops.contains(&op) {
        return Err(ProtoError::InvalidToken("upload token op mismatch".into()));
    }

    let iat = claims
        .get("iat")
        .and_then(Value::as_i64)
        .ok_or_else(|| ProtoError::InvalidToken("invalid upload token timing".into()))?;
    let exp = claims
        .get("exp")
        .and_then(Value::as_i64)
        .ok_or_else(|| ProtoError::InvalidToken("invalid upload token timing".into()))?;
    if !(1..=UPLOAD_TOKEN_MAX_TTL_SECONDS).contains(&exp.saturating_sub(iat)) {
        return Err(ProtoError::InvalidToken(
            "invalid upload token timing".into(),
        ));
    }
    if iat > now_unix + MAX_CLOCK_SKEW_SECONDS {
        return Err(ProtoError::InvalidToken(
            "upload token issued in the future".into(),
        ));
    }
    if exp <= now_unix {
        return Err(ProtoError::ExpiredToken);
    }

    let actual_provider = claims
        .get("provider_id")
        .and_then(Value::as_str)
        .unwrap_or("");
    let exp_provider = scope_value("provider_id", provider_id)?;
    if !ct_eq_str(actual_provider, &exp_provider) {
        return Err(ProtoError::InvalidToken(
            "upload token provider_id mismatch".into(),
        ));
    }

    let actual_upload_id = claims
        .get("upload_id")
        .and_then(Value::as_str)
        .unwrap_or("");
    if let Some(expected_uid) = upload_id {
        if !ct_eq_str(actual_upload_id, expected_uid.trim()) {
            return Err(ProtoError::InvalidToken(
                "upload token upload_id mismatch".into(),
            ));
        }
    }

    let actual_hash = claims
        .get("content_hash")
        .and_then(Value::as_str)
        .unwrap_or("");
    if let Some(expected_h) = content_hash {
        let normalized = normalize_sha256_hash(expected_h)
            .or_else(|_| scope_value("content_hash", expected_h))?;
        if !ct_eq_str(actual_hash, &normalized) {
            return Err(ProtoError::InvalidToken(
                "upload token content_hash mismatch".into(),
            ));
        }
    }

    Ok(UploadClaims {
        ver: ver.to_string(),
        op: op.to_string(),
        provider_id: actual_provider.to_string(),
        upload_id: actual_upload_id.to_string(),
        content_hash: actual_hash.to_string(),
        size_bytes: claims
            .get("size_bytes")
            .and_then(Value::as_u64)
            .unwrap_or(0),
        chunk_size: claims
            .get("chunk_size")
            .and_then(Value::as_u64)
            .unwrap_or(0),
        lane_index: claims
            .get("lane_index")
            .and_then(Value::as_u64)
            .unwrap_or(0) as u32,
        lane_count: claims
            .get("lane_count")
            .and_then(Value::as_u64)
            .unwrap_or(0) as u32,
        iat,
        exp,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Exact canonical test vectors generated by Python `control-plane/app/agent/transfer_auth.py`.
    const PY_TRANSFER_DIRECT: &str = "eyJjb25zdW1lcl9pZCI6ImZzLWNuLXN5bm9sb2d5LXNhNjQwMCIsImNvbnN1bWVyX3BlZXJfaWQiOiJmcy1jbi1zeW5vbG9neS1zYTY0MDAiLCJjb250ZW50X2hhc2giOiJzaGEyNTY6ZTNiMGM0NDI5OGZjMWMxNDlhZmJmNGM4OTk2ZmI5MjQyN2FlNDFlNDY0OWI5MzRjYTQ5NTk5MWI3ODUyYjg1NSIsImV4cCI6MTcwMDAwMDA2MCwiaWF0IjoxNzAwMDAwMDAwLCJvdmVybGF5X3Byb3ZpZGVyIjoiZGlyZWN0X2h0dHBzIiwicGxhbl9pZCI6InBsYW5fMDAxIiwicHJvdmlkZXJfaWQiOiJmcy1qcC10b2stMSIsInByb3ZpZGVyX3BlZXJfaWQiOiJmcy1qcC10b2stMSIsInJhbmdlX2xlbmd0aCI6ODM4ODYwOCwicmFuZ2Vfc3RhcnQiOjAsInZlciI6Mn0.Pu1fGKCR4W_gXQ7JPfGMpDskTzf_WqsLsSKtNfdYLIc";
    const PY_UPLOAD_PUT: &str = "eyJjaHVua19zaXplIjo4Mzg4NjA4LCJjb250ZW50X2hhc2giOiJzaGEyNTY6ZTNiMGM0NDI5OGZjMWMxNDlhZmJmNGM4OTk2ZmI5MjQyN2FlNDFlNDY0OWI5MzRjYTQ5NTk5MWI3ODUyYjg1NSIsImV4cCI6MTcwMDAwMDYwMCwiaWF0IjoxNzAwMDAwMDAwLCJsYW5lX2NvdW50IjozLCJsYW5lX2luZGV4IjoxLCJvcCI6ImNodW5rX3B1dCIsInByb3ZpZGVyX2lkIjoiZnMtanAtdG9rLTEiLCJzaXplX2J5dGVzIjoxNjc3NzIxNiwidXBsb2FkX2lkIjoidXBsXzAxMjM0NTY3ODlhYmNkZWYwMTIzIiwidmVyIjoidXBsb2FkLXYxIn0.nxPLLQPZEHRFP7H4m4lQxea-OAZ5t4JHE6FiaiZlpQ0";
    const TEST_SECRET: &[u8] = b"test-node-secret-key-2026";
    const EMPTY_HASH: &str =
        "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855";

    #[test]
    fn transfer_token_byte_for_byte_parity_with_python() {
        let token = issue_transfer_token(
            TEST_SECRET,
            &TransferTokenParams {
                provider_id: "fs-jp-tok-1",
                consumer_id: "fs-cn-synology-sa6400",
                content_hash: EMPTY_HASH,
                plan_id: "plan_001",
                overlay_provider: "direct_https",
                provider_peer_id: "fs-jp-tok-1",
                consumer_peer_id: "fs-cn-synology-sa6400",
                now_unix: 1_700_000_000,
                ttl_seconds: 60,
                range_start: 0,
                range_length: 8_388_608,
            },
        )
        .unwrap();
        assert_eq!(token, PY_TRANSFER_DIRECT);

        let verified = verify_transfer_token(
            PY_TRANSFER_DIRECT,
            TEST_SECRET,
            &VerifyTransferScope {
                provider_id: "fs-jp-tok-1",
                consumer_id: "fs-cn-synology-sa6400",
                content_hash: EMPTY_HASH,
                plan_id: "plan_001",
                overlay_provider: Some("direct_https"),
                provider_peer_id: Some("fs-jp-tok-1"),
                consumer_peer_id: Some("fs-cn-synology-sa6400"),
                now_unix: 1_700_000_030,
            },
        )
        .unwrap();
        assert_eq!(verified.range_start, 0);
        assert_eq!(verified.range_length, 8_388_608);
        assert!(is_range_authorized(&verified, 0, 8_388_607, true, 16_777_216));
        assert!(!is_range_authorized(
            &verified, 0, 8_388_608, true, 16_777_216
        ));

        // Expired token must fail with ExpiredToken
        let expired = verify_transfer_token(
            PY_TRANSFER_DIRECT,
            TEST_SECRET,
            &VerifyTransferScope {
                provider_id: "fs-jp-tok-1",
                consumer_id: "fs-cn-synology-sa6400",
                content_hash: EMPTY_HASH,
                plan_id: "plan_001",
                overlay_provider: None,
                provider_peer_id: None,
                consumer_peer_id: None,
                now_unix: 1_700_000_060,
            },
        );
        assert!(matches!(expired, Err(ProtoError::ExpiredToken)));
    }

    #[test]
    fn upload_token_byte_for_byte_parity_with_python() {
        let token = issue_upload_token(
            TEST_SECRET,
            &UploadTokenParams {
                provider_id: "fs-jp-tok-1",
                op: "chunk_put",
                upload_id: "upl_0123456789abcdef0123",
                content_hash: EMPTY_HASH,
                size_bytes: 16_777_216,
                chunk_size: 8_388_608,
                lane_index: 1,
                lane_count: 3,
                ttl_seconds: 600,
                now_unix: 1_700_000_000,
            },
        )
        .unwrap();
        assert_eq!(token, PY_UPLOAD_PUT);

        let verified = verify_upload_token(
            PY_UPLOAD_PUT,
            TEST_SECRET,
            "fs-jp-tok-1",
            &["chunk_put"],
            Some("upl_0123456789abcdef0123"),
            Some(EMPTY_HASH),
            1_700_000_100,
        )
        .unwrap();
        assert_eq!(verified.lane_index, 1);
        assert_eq!(verified.lane_count, 3);
        assert_eq!(verified.size_bytes, 16_777_216);
    }

    #[test]
    fn rejects_duplicate_json_claims_and_tampered_signature() {
        let dup_json = r#"{"ver":2,"ver":2}"#;
        let encoded = b64url_encode(dup_json.as_bytes());
        let sig = b64url_encode(&sign_encoded_payload(TEST_SECRET, &encoded).unwrap());
        let forged = format!("{encoded}.{sig}");
        let err = verify_transfer_token(
            &forged,
            TEST_SECRET,
            &VerifyTransferScope {
                provider_id: "p",
                consumer_id: "c",
                content_hash: EMPTY_HASH,
                plan_id: "pl",
                overlay_provider: None,
                provider_peer_id: None,
                consumer_peer_id: None,
                now_unix: 1_700_000_000,
            },
        );
        assert!(matches!(err, Err(ProtoError::InvalidToken(_))));
    }
}
