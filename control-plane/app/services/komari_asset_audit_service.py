"""Ingest asset audit reports produced through a Komari-managed node channel."""
from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from app.core.enums import EventSeverity, EventType
from app.repositories.event_repo import EventRepository
from app.repositories.node_repo import NodeMetricSampleRepository, NodeRepository

SENSITIVE_KEY_PARTS = ("password", "passwd", "token", "secret", "key", "credential", "cookie", "authorization")
# Audit status is authoritative for the latest report.  Remove any stale
# failure marker when a subsequent task completes successfully.
MANAGED_TAG_PREFIXES = (
    "asset_audit_source=",
    "asset_audit_status=",
    "asset_audit_at=",
    "asset_audit_error=",
)


class KomariAssetAuditService:
    """Store redacted read-only asset audit reports for existing nodes."""

    def __init__(
        self,
        node_repo: NodeRepository,
        metric_repo: NodeMetricSampleRepository,
        event_repo: EventRepository,
    ):
        self.node_repo = node_repo
        self.metric_repo = metric_repo
        self.event_repo = event_repo

    async def ingest(self, node_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        node = await self.node_repo.get_by_node_id(node_id)
        if node is None:
            raise LookupError(f"Node {node_id} not found")
        report = self._normalize_report(payload)
        await self.metric_repo.record(
            node_id,
            {
                "probe_results_json": json.dumps(report, ensure_ascii=False, separators=(",", ":")),
            },
            minimum_interval_seconds=0,
        )
        tags = self._merge_asset_tags(getattr(node, "tags", None), report)
        await self.node_repo.update_by_node_id(node_id, {"tags": tags})
        await self._log_event(node_id, report)
        return {
            "node_id": node_id,
            "status": "recorded",
            "source": report["source"],
            "reported_at": report["reported_at"],
        }

    def _normalize_report(self, payload: dict[str, Any]) -> dict[str, Any]:
        source = str(payload.get("source") or "komari-agent")[:64]
        reported_at = str(payload.get("reported_at") or datetime.utcnow().isoformat(timespec="seconds"))[:64]
        return {
            "kind": "asset_audit",
            "source": source,
            "reported_at": reported_at,
            "summary": self._redact(payload.get("summary") or {}),
            "services": self._redact(payload.get("services") or []),
            "ports": self._redact(payload.get("ports") or []),
            "projects": self._redact(payload.get("projects") or []),
            "domains": self._redact(payload.get("domains") or []),
            "logs": self._redact(payload.get("logs") or {}),
            "risks": self._redact(payload.get("risks") or []),
            "raw": self._redact(payload.get("raw") or {}),
        }

    def _redact(self, value: Any) -> Any:
        if isinstance(value, dict):
            result: dict[str, Any] = {}
            for key, item in value.items():
                key_str = str(key)
                if self._is_sensitive_key(key_str):
                    result[key_str] = "***REDACTED***"
                else:
                    result[key_str] = self._redact(item)
            return result
        if isinstance(value, list):
            return [self._redact(item) for item in value[:500]]
        if isinstance(value, tuple):
            return [self._redact(item) for item in value[:500]]
        if isinstance(value, str):
            return value[:4096]
        if isinstance(value, (int, float, bool)) or value is None:
            return value
        return str(value)[:4096]

    def _is_sensitive_key(self, key: str) -> bool:
        lowered = key.lower()
        return any(part in lowered for part in SENSITIVE_KEY_PARTS)

    def _merge_asset_tags(self, existing: str | None, report: dict[str, Any]) -> str:
        kept = []
        for part in str(existing or "").split(";"):
            item = part.strip()
            if not item:
                continue
            if any(item.startswith(prefix) for prefix in MANAGED_TAG_PREFIXES):
                continue
            kept.append(item)
        kept.extend([
            f"asset_audit_source={report['source']}",
            "asset_audit_status=reported",
            f"asset_audit_at={report['reported_at']}",
        ])
        return " ; ".join(kept)

    async def _log_event(self, node_id: str, report: dict[str, Any]) -> None:
        create = getattr(self.event_repo, "create", None)
        if create is None:
            return
        try:
            await create(
                event_id=f"evt_{uuid.uuid4().hex[:16]}",
                event_type=EventType.NODE_STATUS_CHANGE,
                severity=EventSeverity.INFO.value,
                source=node_id,
                payload_json=json.dumps(
                    {"message": f"Asset audit report ingested from {report['source']}"},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            )
        except Exception:
            return
