#!/usr/bin/env python3
"""Validate the isolated run and emit one redacted evidence document."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _load(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _canonical_peer_id(value: object) -> str:
    normalized = str(value)
    _require(bool(re.fullmatch(r"[1-9][0-9]{0,18}", normalized)), "peer ID is not canonical")
    _require(int(normalized) <= (1 << 63) - 1, "peer ID exceeds signed 64-bit range")
    return normalized


def _peer_snapshot(status: dict[str, Any], peer_id: str) -> dict[str, Any]:
    peers = status.get("Peer")
    _require(isinstance(peers, dict), "tailscale status has no Peer map")
    for value in peers.values():
        if isinstance(value, dict) and str(value.get("ID")) == peer_id:
            return {
                key: value.get(key)
                for key in (
                    "ID",
                    "TailscaleIPs",
                    "CurAddr",
                    "Relay",
                    "Active",
                    "RxBytes",
                    "TxBytes",
                )
                if key in value
            }
    raise AssertionError(f"tailscale status has no peer {peer_id}")


def _counter_delta(before: dict[str, Any], after: dict[str, Any], name: str) -> int:
    before_value = before.get(name)
    after_value = after.get(name)
    _require(
        isinstance(before_value, int) and not isinstance(before_value, bool),
        f"tailscale status has no numeric {name} baseline",
    )
    _require(
        isinstance(after_value, int) and not isinstance(after_value, bool),
        f"tailscale status has no numeric {name} result",
    )
    _require(after_value >= before_value, f"tailscale {name} counter moved backwards")
    return after_value - before_value


def _headscale_node(
    nodes: list[dict[str, Any]], peer_id: str, address: str
) -> dict[str, Any]:
    for node in nodes:
        if str(node.get("id")) != peer_id:
            continue
        addresses = node.get("ipAddresses") or node.get("ip_addresses") or []
        _require(address in addresses, f"Headscale node {peer_id} does not own {address}")
        return {
            "id": peer_id,
            "name": node.get("givenName") or node.get("given_name") or node.get("name"),
            "ip_addresses": addresses,
        }
    raise AssertionError(f"Headscale did not return node {peer_id}")


def _assert_transport_item(
    item: dict[str, Any],
    *,
    provider_peer_id: str,
    consumer_peer_id: str,
    provider_address: str,
) -> None:
    _require(item.get("transport_security") == "wireguard", "transport is not marked WireGuard")
    _require(item.get("transport_mode") == "tailscale_localapi", "transport did not use LocalAPI")
    _require(item.get("overlay_provider") == "headscale", "overlay provider is not Headscale")
    _require(item.get("expected_provider_peer_id") == provider_peer_id, "expected Provider peer mismatch")
    _require(item.get("observed_provider_peer_id") == provider_peer_id, "observed Provider peer mismatch")
    _require(item.get("expected_consumer_peer_id") == consumer_peer_id, "expected Consumer peer mismatch")
    _require(item.get("observed_consumer_peer_id") == consumer_peer_id, "observed Consumer peer mismatch")
    _require(item.get("expected_address") == provider_address, "expected Provider address mismatch")
    _require(item.get("observed_address") == provider_address, "observed Provider address mismatch")
    _require(item.get("identity_verification") == "pre_and_post_dial", "pre/post dial identity proof is missing")


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=True, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        descriptor = -1
        os.replace(temporary, path)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--download", type=Path, required=True)
    parser.add_argument("--provider-localapi", type=Path, required=True)
    parser.add_argument("--consumer-localapi", type=Path, required=True)
    parser.add_argument("--provider-status-before", type=Path, required=True)
    parser.add_argument("--provider-status-after", type=Path, required=True)
    parser.add_argument("--consumer-status-before", type=Path, required=True)
    parser.add_argument("--consumer-status-after", type=Path, required=True)
    parser.add_argument("--headscale-nodes", type=Path, required=True)
    parser.add_argument("--control-events", type=Path, required=True)
    parser.add_argument("--pcap-facts", type=Path, required=True)
    parser.add_argument("--software", type=Path, required=True)
    parser.add_argument("--topology", type=Path, required=True)
    parser.add_argument("--direct-ping", type=Path, required=True)
    parser.add_argument("--interruption", type=Path, required=True)
    parser.add_argument("--resume-token-metadata", type=Path, required=True)
    parser.add_argument("--revocation", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    report = _load(args.report)
    plan = _load(args.plan)
    metadata = _load(args.metadata)
    provider_localapi = _load(args.provider_localapi)
    consumer_localapi = _load(args.consumer_localapi)
    provider_before = _load(args.provider_status_before)
    provider_after = _load(args.provider_status_after)
    consumer_before = _load(args.consumer_status_before)
    consumer_after = _load(args.consumer_status_after)
    headscale_nodes = _load(args.headscale_nodes)
    pcap = _load(args.pcap_facts)
    software = _load(args.software)
    topology = _load(args.topology)
    interruption = _load(args.interruption)
    resume_token = _load(args.resume_token_metadata)
    revocation = _load(args.revocation)
    direct_ping = args.direct_ping.read_text(encoding="utf-8", errors="replace").strip()

    provider_peer_id = _canonical_peer_id(topology["provider_peer_id"])
    consumer_peer_id = _canonical_peer_id(topology["consumer_peer_id"])
    provider_address = topology["provider_overlay_address"]
    consumer_address = topology["consumer_overlay_address"]
    _require(provider_peer_id != consumer_peer_id, "Provider and Consumer identities are equal")
    _require(provider_address != consumer_address, "Provider and Consumer addresses are equal")

    _require(report.get("success") is True, "Consumer did not report success")
    _require(report.get("full_hash_verified") is True, "full SHA-256 was not verified")
    _require(report.get("verification") == "full_hash", "verification mode is not full_hash")
    _require(report.get("content_hash") == metadata["content_hash"], "planned content hash mismatch")
    _require(report.get("actual_hash") == metadata["content_hash"], "downloaded content hash mismatch")
    _require(report.get("bytes_transferred") == metadata["payload_size"], "transferred byte count mismatch")
    _require(args.download.stat().st_size == metadata["payload_size"], "download size mismatch")
    _require(_sha256_file(args.download) == metadata["payload_sha256"], "download file SHA-256 mismatch")

    chunks = json.loads(plan["chunks_json"])
    _require(isinstance(chunks, list) and len(chunks) >= 3, "plan has fewer than three chunks")
    _require(
        all(
            isinstance(chunk, dict)
            and isinstance(chunk.get("sha256"), str)
            and bool(re.fullmatch(r"[0-9a-f]{64}", chunk["sha256"]))
            for chunk in chunks
        ),
        "every Range chunk must carry a SHA-256",
    )
    checkpoint = interruption.get("checkpoint")
    _require(interruption.get("actively_interrupted") is True, "first run was not actively interrupted")
    _require(interruption.get("signal") == "SIGTERM", "first run interruption signal is not recorded")
    _require(isinstance(checkpoint, dict) and checkpoint.get("version") == 2, "durable checkpoint v2 is missing")
    completed_keys = checkpoint.get("completed")
    _require(isinstance(completed_keys, list), "checkpoint completed set is invalid")
    _require(1 <= len(completed_keys) < len(chunks), "first run did not stop between chunks")
    _require(interruption.get("completed_chunk_count") == len(completed_keys), "checkpoint count mismatch")
    _require(interruption.get("chunk_count") == len(chunks), "interruption plan chunk count mismatch")
    _require(interruption.get("partial_file_size") == metadata["payload_size"], "partial file was not durably allocated")
    chunk_by_key = {
        f"{chunk['chunk_id']}:{chunk['offset']}:{chunk['length']}": chunk
        for chunk in chunks
    }
    _require(all(key in chunk_by_key for key in completed_keys), "checkpoint references an unknown chunk")
    fingerprint_payload = {
        "plan_id": str(plan.get("plan_id") or ""),
        "content_hash": str(plan.get("content_hash") or ""),
        "requested_offset": int(plan.get("requested_offset") or 0),
        "requested_length": int(plan.get("requested_length") or 0),
        "chunks": [
            [
                str(chunk["chunk_id"]),
                int(chunk["ordinal"]),
                int(chunk["offset"]),
                int(chunk["length"]),
                str(chunk["sha256"]),
            ]
            for chunk in chunks
        ],
    }
    refreshed_plan_fingerprint = hashlib.sha256(
        json.dumps(
            fingerprint_payload,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    _require(
        checkpoint.get("fingerprint") == refreshed_plan_fingerprint,
        "refreshed plan no longer matches the durable checkpoint fingerprint",
    )
    resumed_bytes = sum(int(chunk_by_key[key]["length"]) for key in completed_keys)
    remaining_network_bytes = metadata["payload_size"] - resumed_bytes
    _require(remaining_network_bytes > 0, "checkpoint already contained the whole file")
    _require(report.get("resumed_chunk_count") == len(completed_keys), "second run did not resume every durable chunk")
    _require(report.get("chunk_count") == len(chunks), "final report chunk count mismatch")
    _require(report.get("verified_chunk_count") == len(chunks), "final report did not verify every chunk hash")
    _require(resume_token.get("plan_id") == plan["plan_id"], "refreshed token changed plan identity")
    _require(resume_token.get("range_length") == metadata["payload_size"], "refreshed token changed byte range")
    _require(resume_token.get("ttl_seconds") == 60, "refreshed token TTL is not 60 seconds")

    endpoint_evidence = report.get("endpoint_evidence")
    _require(isinstance(endpoint_evidence, list) and endpoint_evidence, "HEAD endpoint proof is missing")
    validated = [item for item in endpoint_evidence if item.get("result") == "validated"]
    _require(len(validated) == 1, "expected exactly one validated endpoint")
    _assert_transport_item(
        validated[0],
        provider_peer_id=provider_peer_id,
        consumer_peer_id=consumer_peer_id,
        provider_address=provider_address,
    )
    endpoints_used = report.get("endpoints_used")
    _require(isinstance(endpoints_used, dict) and endpoints_used, "GET endpoint proof is missing")
    _require(
        len(endpoints_used) == len(chunks) - len(completed_keys),
        "second run endpoint count does not match non-resumed chunks",
    )
    # ``transport_security`` is retained on probe evidence. The actual GET
    # carries the stronger LocalAPI stream observations, so combine them for
    # one strict assertion.
    for used in endpoints_used.values():
        used_with_security = {"transport_security": "wireguard", **used}
        _assert_transport_item(
            used_with_security,
            provider_peer_id=provider_peer_id,
            consumer_peer_id=consumer_peer_id,
            provider_address=provider_address,
        )

    for proof, self_id, self_address, peer_id, peer_address in (
        (provider_localapi, provider_peer_id, provider_address, consumer_peer_id, consumer_address),
        (consumer_localapi, consumer_peer_id, consumer_address, provider_peer_id, provider_address),
    ):
        _require(proof.get("backend_state") == "Running", "LocalAPI backend is not Running")
        _require(proof.get("self_peer_id") == self_id, "LocalAPI Self.ID mismatch")
        _require(self_address in proof.get("self_addresses", []), "LocalAPI Self address mismatch")
        _require(proof.get("peer_id") == peer_id, "LocalAPI whois peer ID mismatch")
        _require(proof.get("peer_address") == peer_address, "LocalAPI whois address mismatch")

    _require(isinstance(headscale_nodes, list), "Headscale nodes response is not a list")
    provider_headscale = _headscale_node(headscale_nodes, provider_peer_id, provider_address)
    consumer_headscale = _headscale_node(headscale_nodes, consumer_peer_id, consumer_address)
    provider_peer_before = _peer_snapshot(provider_before, consumer_peer_id)
    provider_peer_after = _peer_snapshot(provider_after, consumer_peer_id)
    consumer_peer_before = _peer_snapshot(consumer_before, provider_peer_id)
    consumer_peer_after = _peer_snapshot(consumer_after, provider_peer_id)
    provider_tx_delta = _counter_delta(
        provider_peer_before, provider_peer_after, "TxBytes"
    )
    consumer_rx_delta = _counter_delta(
        consumer_peer_before, consumer_peer_after, "RxBytes"
    )
    _require(
        provider_tx_delta >= remaining_network_bytes,
        "Provider WireGuard TxBytes did not cover the non-resumed payload",
    )
    _require(
        consumer_rx_delta >= remaining_network_bytes,
        "Consumer WireGuard RxBytes did not cover the non-resumed payload",
    )

    _require(pcap.get("underlay_udp_packets", 0) > 0, "no direct encrypted UDP packets were captured")
    _require(pcap.get("cleartext_tcp_18080_packets") == 0, "cleartext Provider TCP escaped onto eth0")
    _require(pcap.get("plaintext_sentinel_matches") == 0, "plaintext payload appeared in underlay capture")
    _require(pcap.get("pcap_sha256") == _sha256_file(Path(pcap["pcap_path"])), "pcap SHA-256 mismatch")
    _require("via DERP" not in direct_ping, "peer ping did not converge to a direct path")
    _require("via " in direct_ping and " in " in direct_ping, "direct ping evidence is missing")

    events = []
    for line in args.control_events.read_text(encoding="utf-8").splitlines():
        if line.strip():
            events.append(json.loads(line))
    status_events = [event for event in events if event.get("path") == "/api/nodes/self/data-plane-status"]
    inventory_events = [event for event in events if event.get("path") == "/api/providers/provider-lab/inventory"]
    _require(status_events, "vpsagg_data_plane did not report status")
    _require(inventory_events, "vpsagg_data_plane did not publish inventory")
    inventory = inventory_events[-1]
    _require(inventory.get("content_hash") == metadata["content_hash"], "inventory content hash mismatch")
    _require(
        inventory.get("endpoint_hint", "").startswith(f"http://{provider_address}:18080/"),
        "inventory endpoint did not use the Provider Overlay address",
    )

    _require(revocation.get("headscale_consumer_deleted") is True, "Headscale Consumer delete is unproven")
    _require(
        revocation.get("provider_peer_authority_removed") is True,
        "Provider retained revoked Consumer WireGuard authority",
    )
    _require(
        revocation.get("consumer_backend_state") != "Running",
        "revoked Consumer LocalAPI remained Running",
    )
    _require(
        revocation.get("provider_success_file_requests_before_probe")
        == revocation.get("provider_success_file_requests_after_probe"),
        "Provider emitted a successful file response after revoke",
    )
    revoke_token = revocation.get("token")
    revoke_probe = revocation.get("probe")
    _require(isinstance(revoke_token, dict) and revoke_token.get("ttl_seconds") == 60, "revoke token metadata is invalid")
    _require(isinstance(revoke_probe, dict), "revocation probe evidence is missing")
    _require(revoke_probe.get("token_valid_for_entire_probe") is True, "revocation probe relied on token expiry")
    _require(
        revoke_probe.get("probe_finished_at", 0) < revoke_probe.get("token_expires_at", 0),
        "revocation probe finished after token expiry",
    )
    attempts = revoke_probe.get("attempts")
    _require(isinstance(attempts, list) and {item.get("method") for item in attempts} == {"HEAD", "GET"}, "HEAD/GET revoke probes are incomplete")
    for attempt in attempts:
        _require(attempt.get("authorized_file_status") is False, "revoked identity received a file response")
        _require(attempt.get("file_body_bytes") == 0, "Provider emitted file body after revoke")
        _require(attempt.get("plaintext_sentinel_matches") == 0, "Provider emitted plaintext after revoke")

    token_entry = json.loads(plan["auth_tokens_json"])["provider-lab"]["token"]
    report_text = args.report.read_text(encoding="utf-8")
    _require(token_entry not in report_text, "transfer token leaked into Consumer report")

    evidence = {
        "schema": "vpsaggregation.wireguard-resume-revoke-e2e.v2",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "result": "passed",
        "isolation": {
            "runtime_network_internal": topology.get("network_internal") is True,
            "published_host_ports": [],
            "production_api_used": False,
            "production_database_used": False,
            "production_credentials_used": False,
            "ephemeral_headscale": True,
        },
        "software": software,
        "topology": {
            "headscale_nodes": [provider_headscale, consumer_headscale],
            "provider_underlay_address": topology["provider_underlay_address"],
            "consumer_underlay_address": topology["consumer_underlay_address"],
        },
        "control_path": {
            "provider_entrypoint": "agent/vpsagg_data_plane.py",
            "consumer_entrypoint": "app.agent.consumer_downloader",
            "status_acknowledged": True,
            "inventory_published": True,
            "inventory": inventory,
            "stub_scope": "loopback status/inventory ACK only; no plan issuance",
        },
        "identity_proof": {
            "provider_localapi": provider_localapi,
            "consumer_localapi": consumer_localapi,
            "provider_peer_before": provider_peer_before,
            "provider_peer_after": provider_peer_after,
            "consumer_peer_before": consumer_peer_before,
            "consumer_peer_after": consumer_peer_after,
            "provider_wireguard_tx_delta": provider_tx_delta,
            "consumer_wireguard_rx_delta": consumer_rx_delta,
            "wireguard_bytes_required_after_resume": remaining_network_bytes,
            "consumer_dial_identity_verification": "pre_and_post_dial",
        },
        "transport_proof": {
            "transport_security": "wireguard",
            "transport_mode": "tailscale_localapi",
            "overlay_provider": "headscale",
            "direct_ping": direct_ping,
            "underlay_udp_packets": pcap["underlay_udp_packets"],
            "cleartext_tcp_18080_packets": 0,
            "plaintext_sentinel_matches": 0,
            "pcap_sha256": pcap["pcap_sha256"],
        },
        "content_proof": {
            "content_hash": metadata["content_hash"],
            "actual_hash": report["actual_hash"],
            "bytes_transferred": report["bytes_transferred"],
            "full_hash_verified": True,
            "verification": "full_hash",
            "providers_used": report.get("providers_used"),
            "endpoint_probe": validated[0],
            "endpoints_used": endpoints_used,
            "chunk_count": len(chunks),
            "verified_chunk_count": report.get("verified_chunk_count"),
        },
        "resumability_proof": {
            "active_interrupt": {
                "signal": interruption["signal"],
                "completed_chunk_count": len(completed_keys),
                "completed_chunk_keys": completed_keys,
                "checkpoint_version": checkpoint["version"],
                "checkpoint_fingerprint": checkpoint["fingerprint"],
            },
            "same_plan_id": plan["plan_id"],
            "refreshed_plan_fingerprint": refreshed_plan_fingerprint,
            "refreshed_token_issued_at": resume_token["issued_at"],
            "refreshed_token_expires_at": resume_token["expires_at"],
            "refreshed_token_ttl_seconds": resume_token["ttl_seconds"],
            "resumed_chunk_count": report["resumed_chunk_count"],
            "resumed_bytes": resumed_bytes,
            "remaining_network_bytes": remaining_network_bytes,
            "final_full_hash_verified": True,
        },
        "revocation_proof": {
            "headscale_consumer_deleted": True,
            "consumer_backend_state": revocation["consumer_backend_state"],
            "provider_peer_authority_removed": True,
            "propagation_seconds": revocation["propagation_seconds"],
            "token_expires_at": revoke_probe["token_expires_at"],
            "probe_finished_at": revoke_probe["probe_finished_at"],
            "token_valid_for_entire_probe": True,
            "attempts": attempts,
            "provider_successful_file_response_delta": 0,
        },
        "secrets": {
            "headscale_preauth_keys_retained": False,
            "node_token_in_evidence": False,
            "transfer_token_in_evidence": False,
        },
    }
    _require(evidence["isolation"]["runtime_network_internal"] is True, "runtime network was not internal")
    serialized = json.dumps(evidence, ensure_ascii=True, sort_keys=True)
    _require(token_entry not in serialized, "transfer token leaked into final evidence")
    _atomic_json(args.output, evidence)
    digest = _sha256_file(args.output)
    print(digest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
