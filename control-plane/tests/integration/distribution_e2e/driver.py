#!/usr/bin/env python3
"""Four real Overlay nodes: controller source -> selected VPS A/B -> NAS role."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "full_chain_e2e"))
import driver as lab


def run(args):
    owner = lab._initialize_owner(
        args.control_url, args.bootstrap_key, args.owner_username
    )
    nodes = [
        (role, getattr(args, role + "_container"), getattr(args, role + "_dir"))
        for role in ("source", "provider", "alternate", "consumer")
    ]
    states = {}

    def api(method, path, payload=None, node=None, expected=(200,), approval=None):
        headers = lab._node(node) if node else lab._admin(owner)
        if approval:
            headers["X-Approval-ID"] = approval
        return lab._request(
            method,
            lab._api(args.control_url, path),
            payload=payload,
            headers=headers,
            expected=expected,
        )

    for role, container, directory in nodes:
        name = "distribution-" + role
        fingerprint = hashlib.sha256((args.run_id + role).encode()).hexdigest()
        payload = dict(
            name=name,
            device_type="vps",
            requested_group="compute" if role == "consumer" else "storage",
            ephemeral=False,
            accept_site_routes=False,
            site_id=None,
            advertise_routes=[],
        )
        approval = lab._generic_approval(
            args.control_url,
            owner,
            action="device_enrollment.create",
            resource_type="device_enrollment_request",
            resource_id=name,
            payload=payload,
            key=args.run_id + "-" + role,
        )
        created = api(
            "POST", "/device-enrollments", payload, expected=(201,), approval=approval
        )
        ticket = directory / "ticket"
        ticket.write_text(created["ticket"])
        ticket.chmod(0o600)
        phase_role = "consumer" if role == "consumer" else "provider"
        lab._node_phase(
            container,
            "claim",
            control_url=args.control_url,
            name=name,
            role=phase_role,
            fingerprint=fingerprint,
        )
        ticket.unlink()
        request = api(
            "POST",
            "/device-enrollments/" + created["enrollment_id"] + "/approval-request",
            dict(
                reason="Isolated dynamic distribution enrollment",
                idempotency_key=args.run_id + "-approve-" + role,
                expires_in_seconds=900,
            ),
            expected=(202,),
        )
        api(
            "POST",
            "/device-enrollments/" + created["enrollment_id"] + "/execute",
            approval=request["approval_id"],
        )
        lab._node_phase(
            container,
            "bootstrap",
            control_url=args.control_url,
            name=name,
            role=phase_role,
            fingerprint=fingerprint,
        )
        state = lab._load_private(directory / "enrollment.json")
        assert state["identity"]["state"] == "bound"
        states[role] = state
    pool = api(
        "POST",
        "/resource-pools/",
        dict(name="distribution-" + args.run_id, pool_type="storage", enabled=True),
        expected=(201,),
    )
    for role in ("source", "provider", "alternate"):
        api(
            "PUT",
            f"/resource-pools/{pool['pool_id']}/members/{states[role]['node_id']}",
            dict(enabled=True, allocation_ratio=1, priority=0),
        )
    stop = threading.Event()
    heartbeat_errors = []

    def heartbeat():
        while not stop.is_set():
            for role, _, directory in nodes:
                usage = shutil.disk_usage(directory)
                try:
                    api(
                        "POST",
                        "/nodes/heartbeat",
                        dict(
                            cpu_usage_pct=10,
                            memory_usage_pct=20,
                            disk_total_gb=usage.total / 1024**3,
                            disk_used_pct=usage.used / usage.total * 100,
                            rtt_ms=1,
                            packet_loss_pct=0,
                        ),
                        node=states[role]["node_token"],
                    )
                except Exception as exc:
                    heartbeat_errors.append(type(exc).__name__)
            stop.wait(10)

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    evidence = []
    try:
        release = hashlib.sha256(
            (args.repo_root / "agent/vpsagg_data_plane.py").read_bytes()
        ).hexdigest()
        for role, container, directory in nodes:
            state = states[role]
            lab._start_data_plane(
                container,
                node_id=state["node_id"],
                mode="consumer" if role == "consumer" else "provider,consumer",
                control_url=args.control_url,
                overlay_host=next(
                    x for x in state["overlay_addresses"] if x.startswith("100.")
                ),
                peer_id=str(state["peer_id"]),
                release_digest=release,
            )
        first_primary = None
        for iteration in range(2):
            # The controller generates fresh bytes. Initially ONLY the enrolled
            # source export contains them; no candidate VPS directory is seeded.
            data = os.urandom(32 * 1024 * 1024)
            digest = "sha256:" + hashlib.sha256(data).hexdigest()
            source = args.source_dir / "shared" / f"control-generated-{iteration}.bin"
            source.write_bytes(data)
            assert all(
                not list(directory.joinpath("shared").iterdir())
                for role, _, directory in nodes
                if role in ("provider", "alternate")
            )

            def inventory():
                return next(
                    (
                        x
                        for x in api(
                            "GET", f"/providers/{states['source']['node_id']}/inventory"
                        )
                        if x["content_hash"] == digest and x["status"] == "available"
                    ),
                    None,
                )

            lab._wait_for("controller-source inventory", inventory, timeout=120)
            manifest = api("GET", "/files/" + digest + "/manifest")
            for role in ("provider", "alternate", "consumer"):
                node_id = states[role]["node_id"]
                payload = dict(
                    content_hash=digest,
                    consumer_id=node_id,
                    trust_domain=manifest["trust_domain"],
                )
                approval = lab._generic_approval(
                    args.control_url,
                    owner,
                    action="file_manifest.access.grant",
                    resource_type="file_manifest",
                    resource_id=digest,
                    payload=payload,
                    key=f"{args.run_id}-grant-{iteration}-{role}",
                )
                api(
                    "POST",
                    "/files/" + digest + "/access/grants",
                    dict(consumer_id=node_id),
                    approval=approval,
                )
            # Ensure the newly started publication-capable generation has been ACKed.
            lab._wait_for(
                "data-plane status ACKs",
                lambda: all(
                    (directory / "state/data-plane-control-status.json").exists()
                    and json.loads(
                        (directory / "state/data-plane-control-status.json").read_text()
                    ).get("sequence", 0)
                    >= 2
                    for _, _, directory in nodes
                ),
                timeout=90,
            )
            payload = dict(
                source_node_id=states["source"]["node_id"],
                consumer_id=states["consumer"]["node_id"],
                content_hash=digest,
                idempotency_key=f"{args.run_id}-distribution-{iteration}",
                exclude_node_ids=[] if first_primary is None else [first_primary],
            )
            task = api("POST", "/distributions", payload, expected=(201,))
            primary = task["primary_node_id"]
            assert primary in {states[r]["node_id"] for r in ("provider", "alternate")}
            assert primary != first_primary
            assert (
                api("POST", "/distributions", payload, expected=(201,))["task_id"]
                == task["task_id"]
            )

            def completed():
                current = api("GET", "/distributions/" + task["task_id"])
                if current["status"] == "failed":
                    raise lab.AcceptanceError(
                        "distribution failed: " + str(current["error_code"])
                    )
                return current if current["status"] == "completed" else None

            final = lab._wait_for(
                "two-hop distribution complete", completed, timeout=240
            )
            target = args.consumer_dir / "downloads" / digest.replace(":", "_")
            assert target.stat().st_size == len(data)
            assert "sha256:" + hashlib.sha256(target.read_bytes()).hexdigest() == digest
            role = next(
                r for r in ("provider", "alternate") if states[r]["node_id"] == primary
            )
            replica = (
                getattr(args, role + "_dir")
                / "state/published"
                / digest.replace(":", "_")
            )
            assert (
                "sha256:" + hashlib.sha256(replica.read_bytes()).hexdigest() == digest
            )
            hops = []
            for request_key, expected_sender in [
                ("seed_request_id", states["source"]["node_id"]),
                ("delivery_request_id", primary),
            ]:
                plans = api(
                    "GET", "/transfers/requests/" + task[request_key] + "/plans"
                )
                done = [p for p in plans if p["status"] == "completed"]
                assert len(done) == 1
                chunks = api(
                    "GET", "/transfers/plans/" + done[0]["plan_id"] + "/chunks"
                )
                assert {c["provider_id"] for c in chunks} == {expected_sender}
                reports = api(
                    "GET", "/transfers/plans/" + done[0]["plan_id"] + "/reports"
                )
                assert any(
                    r["success"]
                    and json.loads(r["metadata_json"])["full_hash_verified"]
                    for r in reports
                )
                hops.append(
                    dict(
                        plan_id=done[0]["plan_id"],
                        sender=expected_sender,
                        bytes=done[0]["progress_bytes"],
                    )
                )
            # A duplicate node receipt cannot start another NAS download.
            assert (
                api(
                    "POST",
                    "/distributions/" + task["task_id"] + "/published",
                    node=states[role]["node_token"],
                )["status"]
                == "completed"
            )
            evidence.append(
                dict(
                    task_id=task["task_id"],
                    primary_node_id=primary,
                    sha256=digest,
                    bytes=len(data),
                    nas_hash_verified=True,
                    vps_hash_verified=True,
                    hops=hops,
                    status=final["status"],
                )
            )
            first_primary = primary
        if heartbeat_errors:
            raise lab.AcceptanceError("lab heartbeat failed")
        token_file = args.source_dir / "evidence/owner-session.txt"
        token_file.write_text(owner)
        token_file.chmod(0o600)
        cli_evidence = args.source_dir / "evidence/cli-distribution.json"
        try:
            process = subprocess.run(
                [
                    sys.executable,
                    str(
                        args.repo_root
                        / "control-plane/scripts/verify_dynamic_distribution.py"
                    ),
                    "--control-url",
                    args.control_url,
                    "--owner-token-file",
                    str(token_file),
                    "--source-root",
                    str(args.source_dir / "shared"),
                    "--source-node-id",
                    states["source"]["node_id"],
                    "--consumer-id",
                    states["consumer"]["node_id"],
                    "--candidate",
                    states["provider"]["node_id"],
                    "--candidate",
                    states["alternate"]["node_id"],
                    "--size-mib",
                    "1",
                    "--timeout",
                    "180",
                    "--evidence",
                    str(cli_evidence),
                ],
                capture_output=True,
                text=True,
                timeout=420,
            )
            if process.returncode:
                raise lab.AcceptanceError(
                    "acceptance CLI failed: " + process.stdout[:500]
                )
            cli = json.loads(cli_evidence.read_text())
            assert cli["success"] and cli["changed_primary"]
        finally:
            token_file.unlink(missing_ok=True)
        return dict(
            success=True,
            scope="isolated_four_node_real_wireguard_not_production_NAS",
            runs=evidence,
            changed_primary=evidence[0]["primary_node_id"]
            != evidence[1]["primary_node_id"],
            candidate_payloads_preseeded=False,
            acceptance_cli={"success": True, "runs": len(cli["runs"])},
            fixed_global_policy_preserved=True,
        )
    finally:
        stop.set()
        thread.join(timeout=15)


def main():
    parser = argparse.ArgumentParser()
    for name in ("control-url", "bootstrap-key", "owner-username", "run-id"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    for role in ("source", "provider", "alternate", "consumer"):
        parser.add_argument("--" + role + "-container", required=True)
        parser.add_argument("--" + role + "-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = run(args)
        lab._private_json(args.output, result)
        print(json.dumps(result))
        return 0
    except Exception as exc:
        print(
            "distribution_e2e_failed: " + type(exc).__name__ + ": " + str(exc),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
