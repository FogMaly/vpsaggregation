"""Python <-> Rust relay-v2 wire contract.

The Rust sidecar/consumer/provider deserialize what this control plane emits; their
full-stack test only talks to a Rust mock CP. This test renders the REAL payloads and
capability tokens into `rust/crates/fognas-proto/tests/fixtures/relay_v2_contract.json`,
which `fognas-proto/tests/relay_v2_contract.rs` deserializes and verifies.

If a payload changes, this test fails until the fixture is regenerated:
    VPSAGG_DISABLE_ENV_FILES=1 python -m tests.unit.test_relay_v2_contract
then rerun `cargo test -p fognas-proto --test relay_v2_contract`.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from app.agent.transfer_auth import issue_upload_token
from app.api.routes.relay_v2 import RelayV2CompleteRequest
from app.services.relay_v2_service import RelayV2ProviderBinding, RelayV2SessionStore

FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "rust"
    / "crates"
    / "fognas-proto"
    / "tests"
    / "fixtures"
    / "relay_v2_contract.json"
)
NODE_SECRET = "contract-node-secret"
PROVIDER_ID = "fs-jp-contract"
TRANSFER_ID = "r2_00112233445566778899"
CONTENT_HASH = "sha256:" + "ab" * 32
ISSUED_AT = 1_800_000_000
TOKEN_TTL = 7200


def _render() -> dict:
    tokens = {
        op: issue_upload_token(
            NODE_SECRET,
            provider_id=PROVIDER_ID,
            op=op,
            upload_id=TRANSFER_ID,
            content_hash=CONTENT_HASH,
            ttl_seconds=TOKEN_TTL,
            now=ISSUED_AT,
        )
        for op in ("relay_put", "relay_get", "relay_ack")
    }
    store = RelayV2SessionStore()
    sess = store.create_session(
        file_name="clip.bin",
        size_bytes=5 * 1024 * 1024 + 7,
        content_hash=CONTENT_HASH,
        blake3_hash="cd" * 32,
        requested_chunk_size=None,
        uploader_node_id="fs-win-desktop",
        target_node_id="fs-cn-synology-sa6400",
        target_folder="volume3/FogMaly/影视",
        is_micro_bundle=False,
        providers=[
            RelayV2ProviderBinding(
                provider_id=pid,
                base_url=f"https://{pid}.example:18444",
                parallelism_cap=4,
                relay_put_token=tokens["relay_put"],
                relay_get_token=tokens["relay_get"],
                relay_ack_token=tokens["relay_ack"],
                expires_at="2027-01-01T00:00:00Z",
            )
            for pid in (PROVIDER_ID, "fs-sg-contract")
        ],
        transfer_id=TRANSFER_ID,
    )
    # Freeze clock-derived fields so the fixture is deterministic
    sess.created_at = datetime(2027, 1, 1)
    sess.expires_at = datetime(2027, 1, 1, 0, 30)
    claimed = store.claim_pending_for_consumer("fs-cn-synology-sa6400", "nas-rs:1")
    assert [s.transfer_id for s in claimed] == [TRANSFER_ID]
    return {
        "token_params": {
            "node_secret": NODE_SECRET,
            "provider_id": PROVIDER_ID,
            "upload_id": TRANSFER_ID,
            "content_hash": CONTENT_HASH,
            "issued_at": ISSUED_AT,
            "ttl_seconds": TOKEN_TTL,
        },
        "tokens": tokens,
        "init_response": sess.uploader_payload(),
        "pending_sessions": [s.consumer_payload() for s in claimed],
    }


def test_relay_v2_fixture_matches_control_plane_payloads() -> None:
    assert FIXTURE.is_file(), f"missing {FIXTURE}; regenerate (see module docstring)"
    assert json.loads(FIXTURE.read_text(encoding="utf-8")) == _render(), (
        "relay-v2 payloads changed: regenerate the fixture and rerun the Rust contract test"
    )


def test_rust_completion_report_parses_on_control_plane() -> None:
    # Exactly what fognas-consumer serializes (skip_serializing_if drops None fields)
    for body in (
        {
            "success": True,
            "landed_path": "/volume3/FogNAS/FogMaly/clip.bin",
            "unpacked_files": [],
            "bytes_transferred": 5242887,
            "duration_ms": 900,
            "avg_mbps": 46.6,
        },
        {
            "success": False,
            "unpacked_files": [],
            "bytes_transferred": 0,
            "duration_ms": 0,
            "avg_mbps": 0.0,
            "error": "staging open failed: disk full",
        },
    ):
        RelayV2CompleteRequest.model_validate(body)


if __name__ == "__main__":
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(json.dumps(_render(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {FIXTURE}")
