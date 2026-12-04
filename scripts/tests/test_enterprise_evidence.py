from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "validate_enterprise_evidence.py"
SPEC = importlib.util.spec_from_file_location("enterprise_evidence", SCRIPT)
assert SPEC and SPEC.loader
enterprise_evidence = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = enterprise_evidence
SPEC.loader.exec_module(enterprise_evidence)


class EnterpriseEvidenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.private_key = Ed25519PrivateKey.generate()
        public = self.private_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self.public_key_path = self.root / "evidence-public.pem"
        self.public_key_path.write_bytes(public)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def bundle(self) -> dict:
        artifacts = []
        for kind in sorted(enterprise_evidence.REQUIRED_ARTIFACT_KINDS):
            path = self.root / f"{kind}.json"
            path.write_text(json.dumps({"kind": kind, "status": "captured"}), encoding="utf-8")
            artifacts.append(
                {
                    "kind": kind,
                    "path": path.name,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    "source_host": "validation-host-01",
                    "captured_at": "2026-07-19T12:30:00Z",
                    "command": f"approved-validator capture {kind}",
                }
            )
        bundle = {
            "schema_version": 1,
            "evidence_mode": "real",
            "run_id": "run-20260719-productionlike",
            "environment": {
                "name": "staging-mesh-01",
                "infrastructure_id": "infra-20260719-a",
                "disposable": True,
                "started_at": "2026-07-19T12:00:00Z",
                "finished_at": "2026-07-19T13:00:00Z",
            },
            "operators": {"executor": "operator-alice", "approver": "operator-bob"},
            "sites": [
                {
                    "site_id": "site-tokyo",
                    "failure_domain": "fd-tokyo",
                    "gateway_ids": ["tokyo-gw-01", "tokyo-gw-02"],
                },
                {
                    "site_id": "site-frankfurt",
                    "failure_domain": "fd-frankfurt",
                    "gateway_ids": ["fra-gw-01", "fra-gw-02"],
                },
            ],
            "relays": [
                {
                    "relay_id": f"relay-{region}-{index}",
                    "region": region,
                    "failure_domain": f"fd-{region}-{index}",
                }
                for region in ("tokyo", "frankfurt", "america")
                for index in (1, 2)
            ],
            "recovery": {
                "api": {
                    "rto_seconds": 120,
                    "rpo_seconds": 30,
                    "restored_revision": "revision-api-001",
                },
                "headscale": {
                    "rto_seconds": 600,
                    "rpo_seconds": 180,
                    "restored_revision": "revision-headscale-001",
                },
                "postgres_pitr": {
                    "backup_id": "backup-20260719-001",
                    "wal_end_lsn": "0/16B6C50",
                    "target_time": "2026-07-19T12:20:00Z",
                    "restored_time": "2026-07-19T12:20:20Z",
                },
            },
            "capacity": {
                "profiles": [
                    {
                        "profile": profile,
                        "registered_nodes": targets["registered_nodes"],
                        "simultaneously_reconnecting": targets[
                            "simultaneously_reconnecting"
                        ],
                        "api_p95_ms": 75,
                        "api_p99_ms": 140,
                        "policy_propagation_p99_seconds": 30,
                        "relay_throughput_mbps": 950,
                        "database_growth_bytes": 104857600,
                        "estimated_monthly_cost_usd": 250,
                    }
                    for profile, targets in enterprise_evidence.PROFILE_TARGETS.items()
                ]
            },
            "network": {
                "path_switch_count": 4,
                "relay_failover_seconds": 12,
                "site_failover_seconds": 25,
            },
            "artifacts": artifacts,
        }
        signature = self.private_key.sign(enterprise_evidence.canonical_payload(bundle))
        bundle["signature"] = {
            "algorithm": "ed25519",
            "key_id": "validation-signing-2026",
            "value": base64.b64encode(signature).decode("ascii"),
        }
        return bundle

    def validate(self, bundle: dict) -> list[str]:
        return enterprise_evidence.validate_bundle(
            bundle,
            bundle_root=self.root,
            public_key_path=self.public_key_path,
        )

    def resign(self, bundle: dict) -> None:
        bundle["signature"]["value"] = base64.b64encode(
            self.private_key.sign(enterprise_evidence.canonical_payload(bundle))
        ).decode("ascii")

    def test_complete_signed_real_bundle_passes(self) -> None:
        self.assertEqual(self.validate(self.bundle()), [])

    def test_simulated_bundle_never_passes_even_when_signed(self) -> None:
        bundle = self.bundle()
        bundle["evidence_mode"] = "simulated"
        self.resign(bundle)
        errors = self.validate(bundle)
        self.assertTrue(any("evidence_mode must be real" in error for error in errors))

    def test_tampered_artifact_and_signature_are_rejected(self) -> None:
        bundle = self.bundle()
        (self.root / bundle["artifacts"][0]["path"]).write_text("tampered", encoding="utf-8")
        bundle["capacity"]["profiles"][2]["registered_nodes"] = 9_999
        errors = self.validate(bundle)
        self.assertTrue(any("sha256 does not match" in error for error in errors))
        self.assertTrue(any("signature is invalid" in error for error in errors))
        self.assertTrue(any("below 10000" in error for error in errors))

    def test_same_operator_and_missed_rto_are_rejected(self) -> None:
        bundle = self.bundle()
        bundle["operators"]["approver"] = bundle["operators"]["executor"]
        bundle["recovery"]["api"]["rto_seconds"] = 301
        self.resign(bundle)
        errors = self.validate(bundle)
        self.assertTrue(any("different principals" in error for error in errors))
        self.assertTrue(any("rto_seconds exceeds 300" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
