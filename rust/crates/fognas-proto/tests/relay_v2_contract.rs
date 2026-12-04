//! Python control plane <-> Rust wire contract for relay-v2.
//!
//! `fixtures/relay_v2_contract.json` is rendered by the REAL control plane
//! (`control-plane/tests/unit/test_relay_v2_contract.py`), which also fails when its
//! payloads drift from the fixture. This side proves the Rust structs still accept
//! those payloads and that providers accept the tokens Python signs.

use fognas_proto::auth::verify_upload_token;
use fognas_proto::schema::{RelayV2InitResponse, RelayV2PendingSession};
use serde_json::Value;

fn fixture() -> Value {
    let raw = include_str!("fixtures/relay_v2_contract.json");
    serde_json::from_str(raw).expect("fixture is valid JSON")
}

#[test]
fn uploader_init_payload_deserializes() {
    let fx = fixture();
    let init: RelayV2InitResponse =
        serde_json::from_value(fx["init_response"].clone()).expect("init payload matches RelayV2InitResponse");
    assert_eq!(init.mode, "relay_v2");
    assert_eq!(init.total_chunks as usize, init.chunk_routes.len());
    assert_eq!(init.relay_chunk_ttl_seconds, Some(3600));
    assert!(init.providers.iter().all(|p| p.put_url_template.contains("{chunk_index}")));
    let covered: u64 = init.chunk_routes.iter().map(|r| r.length).sum();
    assert_eq!(covered, init.size_bytes);
    // Every route must name a provider the uploader holds a put token for
    for r in &init.chunk_routes {
        assert!(r
            .provider_ids
            .iter()
            .all(|pid| init.providers.iter().any(|p| &p.provider_id == pid)));
    }
}

#[test]
fn consumer_pending_payload_deserializes() {
    let fx = fixture();
    let pending: Vec<RelayV2PendingSession> = serde_json::from_value(fx["pending_sessions"].clone())
        .expect("pending payload matches RelayV2PendingSession");
    assert_eq!(pending.len(), 1);
    let s = &pending[0];
    assert_eq!(s.claimed_by.as_deref(), Some("nas-rs:1"));
    assert!(s
        .providers
        .iter()
        .all(|p| p.get_url_template.contains("{chunk_index}") && p.delete_url_template.contains("{chunk_index}")));
    assert_eq!(s.target_folder.as_deref(), Some("volume3/FogMaly/影视"));
}

#[test]
fn provider_accepts_python_signed_relay_tokens_with_correct_scope() {
    let fx = fixture();
    let p = &fx["token_params"];
    let secret = p["node_secret"].as_str().unwrap().as_bytes();
    let provider_id = p["provider_id"].as_str().unwrap();
    let upload_id = p["upload_id"].as_str().unwrap();
    let now = p["issued_at"].as_i64().unwrap() + 60;

    for op in ["relay_put", "relay_get", "relay_ack"] {
        let tok = fx["tokens"][op].as_str().unwrap();
        // Same op set the provider's relay handlers accept
        let accepted: &[&str] = match op {
            "relay_put" => &["relay_put", "chunk_put"],
            "relay_get" => &["relay_get", "chunk_get"],
            _ => &["relay_ack", "cleanup"],
        };
        let claims = verify_upload_token(tok, secret, provider_id, accepted, Some(upload_id), None, now)
            .unwrap_or_else(|e| panic!("{op} token rejected: {e}"));
        assert_eq!(claims.op, op);
    }

    // Capability separation: an uploader's put token must not read chunks
    let put = fx["tokens"]["relay_put"].as_str().unwrap();
    assert!(verify_upload_token(put, secret, provider_id, &["relay_get", "chunk_get"], Some(upload_id), None, now).is_err());
    // Scoped to provider and transfer, and expires
    assert!(verify_upload_token(put, secret, "fs-other", &["relay_put"], Some(upload_id), None, now).is_err());
    assert!(verify_upload_token(put, secret, provider_id, &["relay_put"], Some("r2_other"), None, now).is_err());
    let expired_at = p["issued_at"].as_i64().unwrap() + p["ttl_seconds"].as_i64().unwrap() + 120;
    assert!(verify_upload_token(put, secret, provider_id, &["relay_put"], Some(upload_id), None, expired_at).is_err());
}
