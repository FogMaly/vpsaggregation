"""Tests for Komari-backed asset audit ingestion."""
from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.services.komari_asset_audit_service import KomariAssetAuditService


class KomariAssetAuditServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_records_redacted_asset_audit_sample_and_updates_tags(self) -> None:
        node = SimpleNamespace(
            node_id="komari-node",
            tags="owner=ops ; asset_audit_error=exec_runner_no_result",
        )
        node_repo = SimpleNamespace(
            get_by_node_id=AsyncMock(return_value=node),
            update_by_node_id=AsyncMock(return_value=node),
        )
        metric_repo = SimpleNamespace(record=AsyncMock(return_value=SimpleNamespace(id=1)))
        event_repo = SimpleNamespace(create=AsyncMock())
        service = KomariAssetAuditService(node_repo, metric_repo, event_repo)

        result = await service.ingest(
            "komari-node",
            {
                "source": "komari-agent",
                "summary": {
                    "listening_ports": [22, 80, 443],
                    "public_endpoints": ["https://example.test"],
                    "secret": "must-not-survive",
                },
                "services": [{"name": "nginx", "status": "running", "token": "abc"}],
                "risks": [{"severity": "high", "message": "ssh password login enabled"}],
            },
        )

        self.assertEqual(result["node_id"], "komari-node")
        self.assertEqual(result["status"], "recorded")
        metric_repo.record.assert_awaited_once()
        _, values = metric_repo.record.await_args.args
        stored = json.loads(values["probe_results_json"])
        self.assertEqual(stored["source"], "komari-agent")
        self.assertEqual(stored["summary"]["listening_ports"], [22, 80, 443])
        self.assertEqual(stored["summary"]["secret"], "***REDACTED***")
        self.assertEqual(stored["services"][0]["token"], "***REDACTED***")
        node_repo.update_by_node_id.assert_awaited_once()
        update_values = node_repo.update_by_node_id.await_args.args[1]
        self.assertIn("asset_audit_source=komari-agent", update_values["tags"])
        self.assertIn("asset_audit_status=reported", update_values["tags"])
        self.assertNotIn("asset_audit_error=", update_values["tags"])


if __name__ == "__main__":
    unittest.main()
