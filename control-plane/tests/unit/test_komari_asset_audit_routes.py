"""Route tests for Komari-backed asset audit ingestion."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import HTTPException


class KomariAssetAuditRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_asset_audit_route_requires_node_ownership(self):
        from app.api.routes import komari
        from app.core.principal import NodePrincipal

        with self.assertRaises(HTTPException) as raised:
            await komari.ingest_asset_audit(
                node_id="node-b",
                payload={"source": "komari-agent"},
                principal=NodePrincipal(node_id="node-a"),
                service=SimpleNamespace(),
            )
        self.assertEqual(raised.exception.status_code, 403)

    async def test_asset_audit_route_records_for_matching_node(self):
        from app.api.routes import komari
        from app.core.principal import NodePrincipal

        service = SimpleNamespace(ingest=AsyncMock(return_value={"status": "recorded", "node_id": "node-a"}))
        result = await komari.ingest_asset_audit(
            node_id="node-a",
            payload={"source": "komari-agent", "summary": {"listening_ports": [22]}},
            principal=NodePrincipal(node_id="node-a"),
            service=service,
        )

        self.assertEqual(result["status"], "recorded")
        service.ingest.assert_awaited_once_with(
            "node-a",
            {"source": "komari-agent", "summary": {"listening_ports": [22]}},
        )


if __name__ == "__main__":
    unittest.main()
