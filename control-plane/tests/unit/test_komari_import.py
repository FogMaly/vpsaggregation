"""Tests for safe Komari metadata conversion."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.core.enums import NodeStatus
from app.services.komari_import_service import KomariImportService


class KomariImportMetadataTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = KomariImportService.__new__(KomariImportService)

    def test_maps_operational_metadata_without_client_token(self) -> None:
        row = self.service._row_from_mapping(
            {
                "uuid": "d16f6c7a-0509-440e-ab26-68b523d6ff51",
                "name": "HK edge",
                "token": "must-not-be-imported",
                "virtualization": "kvm",
                "remark": "Primary; route",
                "public_remark": "Hong Kong",
                "price": 41.92,
                "billing_cycle": 30,
                "currency": "CNY",
                "auto_renewal": 1,
                "traffic_limit": 10995116277760,
                "traffic_limit_type": "max",
                "expired_at": "2026-06-28 00:00:00.0000000",
                "version": "1.0.0",
            }
        )

        self.assertEqual(row.virtualization, "kvm")
        tags = self.service._merge_tags(None, row, source_name="komari-archive-20260715")
        self.assertIn("migration_source=komari-archive-20260715", tags)
        self.assertIn("legacy_note=Primary, route / Hong Kong", tags)
        self.assertIn("legacy_billing=41.92 CNY / 30 天 · 自动续费", tags)
        self.assertIn("expired_at=2026-06-28", tags)
        self.assertIn("traffic_limit_bytes=10995116277760", tags)
        self.assertNotIn("must-not-be-imported", tags)

    def test_reimport_replaces_managed_metadata_without_duplicates(self) -> None:
        row = self.service._row_from_mapping(
            {
                "uuid": "d16f6c7a-0509-440e-ab26-68b523d6ff51",
                "name": "HK edge",
                "remark": "Updated",
                "price": 10,
                "billing_cycle": 365,
                "currency": "USD",
            }
        )
        existing = (
            "owner=ops ; source=komari-old ; komari_uuid=old ; legacy_note=Old ; "
            "legacy_billing=Old ; expired_at=2025-01-01"
        )

        tags = self.service._merge_tags(existing, row, source_name="komari-archive-20260715")

        self.assertIn("owner=ops", tags)
        self.assertIn("legacy_note=Updated", tags)
        self.assertIn("legacy_billing=10 USD / 365 天", tags)
        self.assertNotIn("legacy_note=Old", tags)
        self.assertNotIn("komari_uuid=old", tags)


class KomariImportMatchingTests(unittest.IsolatedAsyncioTestCase):
    async def test_unique_name_can_merge_only_into_unstarted_draft(self) -> None:
        candidate = SimpleNamespace(status=NodeStatus.DRAFT, last_heartbeat_at=None)
        repo = SimpleNamespace(
            get_by_ip_address=AsyncMock(return_value=None),
            list=AsyncMock(return_value=[candidate]),
        )
        service = KomariImportService.__new__(KomariImportService)
        service.node_repo = repo
        row = service._row_from_mapping({"uuid": "one", "name": "群晖", "ipv4": "120.41.199.183"})

        matched = await service._find_existing(row, allow_name_match=True)

        self.assertIs(matched, candidate)

    async def test_duplicate_source_name_does_not_use_name_fallback(self) -> None:
        repo = SimpleNamespace(
            get_by_ip_address=AsyncMock(return_value=None),
            list=AsyncMock(),
        )
        service = KomariImportService.__new__(KomariImportService)
        service.node_repo = repo
        row = service._row_from_mapping({"uuid": "two", "name": "duplicate", "ipv4": "203.0.113.10"})

        matched = await service._find_existing(row, allow_name_match=False)

        self.assertIsNone(matched)
        repo.list.assert_not_awaited()

    async def test_unique_draft_name_match_can_refresh_changed_ip(self) -> None:
        service = KomariImportService.__new__(KomariImportService)
        row = service._row_from_mapping({"uuid": "three", "name": "群晖", "ipv4": "120.41.199.183"})
        node = SimpleNamespace(
            node_id="legacy-ui-synology",
            name="群晖",
            status=NodeStatus.DRAFT,
            last_heartbeat_at=None,
            tags="migration_source=legacy_frontend_nodes",
        )

        self.assertTrue(
            service._may_replace_ip(node, row, node_id="komari-three", allow_name_match=True)
        )


if __name__ == "__main__":
    unittest.main()
