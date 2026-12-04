"""
Read-only Komari import and sync service.
"""
from __future__ import annotations

import ipaddress
import json
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, List, Optional

from app.core.enums import EventSeverity, EventType, NodeStatus
from app.models.node import NodeHeartbeatUpdate, NodeORM
from app.repositories.event_repo import EventRepository
from app.repositories.node_repo import NodeRepository
from app.services.node_service import NodeService


FLAG_REGIONS = {
    "🇭🇰": "HK",
    "🇯🇵": "JP",
    "🇨🇳": "CN",
    "🇺🇸": "US",
    "🇬🇧": "GB",
    "🇳🇱": "NL",
    "🇻🇳": "VN",
    "🇰🇷": "KR",
}


@dataclass(slots=True)
class KomariClientRow:
    uuid: str
    name: str
    ipv4: Optional[str] = None
    ipv6: Optional[str] = None
    region: Optional[str] = None
    os: Optional[str] = None
    kernel_version: Optional[str] = None
    arch: Optional[str] = None
    virtualization: Optional[str] = None
    cpu_name: Optional[str] = None
    cpu_cores: Optional[int] = None
    mem_total: Optional[int] = None
    disk_total: Optional[int] = None
    version: Optional[str] = None
    node_group: Optional[str] = None
    tags: Optional[str] = None
    remark: Optional[str] = None
    public_remark: Optional[str] = None
    hidden: Optional[bool] = None
    weight: Optional[int] = None
    price: Optional[float] = None
    billing_cycle: Optional[int] = None
    auto_renewal: Optional[bool] = None
    currency: Optional[str] = None
    traffic_limit: Optional[int] = None
    traffic_limit_type: Optional[str] = None
    expired_at: Optional[str] = None
    last_seen: Optional[str] = None
    last_cpu: Optional[float] = None
    last_ram: Optional[int] = None
    last_ram_total: Optional[int] = None
    last_disk: Optional[int] = None
    last_disk_total: Optional[int] = None
    last_load: Optional[float] = None
    connections: Optional[int] = None
    connections_udp: Optional[int] = None


class KomariImportService:
    """Import Komari clients from a read-only SQLite database into nodes."""

    def __init__(self, node_repo: NodeRepository, event_repo: EventRepository):
        self.node_repo = node_repo
        self.event_repo = event_repo
        self.node_service = NodeService(node_repo, event_repo)

    def read_sqlite(self, sqlite_path: str | Path) -> List[KomariClientRow]:
        """Read Komari client and latest record rows from a SQLite database file."""
        db_path = Path(sqlite_path)
        if not db_path.exists():
            raise FileNotFoundError(f"Komari database not found: {db_path}")
        uri = f"file:{db_path}?mode=ro"
        with sqlite3.connect(uri, uri=True) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(KOMARI_CLIENTS_QUERY).fetchall()
        return [self._row_from_mapping(dict(row)) for row in rows]

    def read_json(self, json_path: str | Path) -> List[KomariClientRow]:
        """Read exported Komari clients from a JSON file."""
        data = json.loads(Path(json_path).read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError("Komari export JSON must be a list")
        return [self._row_from_mapping(item) for item in data if isinstance(item, dict)]

    async def import_rows(
        self,
        rows: Iterable[KomariClientRow],
        *,
        source_name: str = "komari",
        keep_draft: bool = True,
        sync_metrics: bool = True,
    ) -> dict[str, Any]:
        """Create or update local node rows from Komari client rows."""
        created: list[str] = []
        updated: list[str] = []
        skipped: list[dict[str, str]] = []
        errors: list[dict[str, str]] = []
        rows_list = list(rows)
        source_name_counts = Counter(row.name for row in rows_list if row.name)

        for row in rows_list:
            try:
                if not row.uuid:
                    skipped.append({"name": row.name, "reason": "missing_uuid"})
                    continue
                node_id = self.node_id_for_uuid(row.uuid)
                allow_name_match = bool(row.name and source_name_counts[row.name] == 1)
                existing = await self.node_repo.get_by_node_id(node_id)
                if existing is None:
                    existing = await self._find_existing(
                        row,
                        allow_name_match=allow_name_match,
                    )
                if existing is None:
                    created_node = await self._create_node(row, node_id=node_id, source_name=source_name)
                    existing = created_node
                    created.append(created_node.node_id)
                else:
                    await self._update_node_metadata(
                        existing,
                        row,
                        source_name=source_name,
                        keep_draft=keep_draft,
                        replace_ip=self._may_replace_ip(
                            existing,
                            row,
                            node_id=node_id,
                            allow_name_match=allow_name_match,
                        ),
                    )
                    updated.append(existing.node_id)

                if sync_metrics and existing:
                    await self._sync_latest_metrics(existing.node_id, row, keep_draft=keep_draft)
            except Exception as exc:  # pragma: no cover - defensive import reporting
                errors.append({"uuid": row.uuid, "name": row.name, "error": str(exc)})

        await self._log_import_event(source_name, len(rows_list), len(created), len(updated), len(errors))
        return {
            "source": source_name,
            "total": len(rows_list),
            "created": created,
            "updated": updated,
            "skipped": skipped,
            "errors": errors,
        }

    async def _create_node(self, row: KomariClientRow, *, node_id: str, source_name: str) -> NodeORM:
        credential = self.node_service.credential_manager.next_material(node_id)
        node = await self.node_repo.create(
            node_id=node_id,
            name=row.name or node_id,
            ip_address=self._best_ip(row) or "",
            region=self._normalize_region(row.region),
            status=NodeStatus.DRAFT,
            access_token_hash=credential.token_hash,
            access_token_prefix=credential.token_prefix,
            access_token_version=credential.version,
            access_token_revoked_at=None,
            access_token_legacy_ciphertext=None,
            role="worker",
            priority=0,
            tags=self._merge_tags(None, row, source_name=source_name),
            cpu_cores=row.cpu_cores,
            cpu_name=self._truncate(row.cpu_name, 128),
            memory_total_mb=self._bytes_to_mb(row.mem_total),
            disk_total_gb=self._bytes_to_gb(row.disk_total),
            disk_used_pct=self._used_pct(row.last_disk, row.last_disk_total),
            load1=row.last_load,
            tcp_connections=row.connections,
            udp_connections=row.connections_udp,
            os_name=self._truncate(row.os, 128),
            kernel_version=self._truncate(row.kernel_version, 128),
            architecture=self._truncate(row.arch, 32),
            virtualization=self._truncate(row.virtualization, 64),
        )
        await self.node_repo.session.flush()
        return node

    async def _update_node_metadata(
        self,
        node: NodeORM,
        row: KomariClientRow,
        *,
        source_name: str,
        keep_draft: bool,
        replace_ip: bool = False,
    ) -> None:
        values: dict[str, Any] = {
            "tags": self._merge_tags(node.tags, row, source_name=source_name),
        }
        if row.name and node.name != row.name:
            values["name"] = row.name
        best_ip = self._best_ip(row)
        if best_ip and (replace_ip or not node.ip_address or node.ip_address in {"--", "0.0.0.0", "127.0.0.1"}):
            values["ip_address"] = best_ip
        region = self._normalize_region(row.region)
        if region != "--" and (not node.region or node.region == "--"):
            values["region"] = region
        optional_values = {
            "cpu_cores": row.cpu_cores,
            "cpu_name": self._truncate(row.cpu_name, 128),
            "memory_total_mb": self._bytes_to_mb(row.mem_total),
            "disk_total_gb": self._bytes_to_gb(row.disk_total),
            "disk_used_pct": self._used_pct(row.last_disk, row.last_disk_total),
            "load1": row.last_load,
            "tcp_connections": row.connections,
            "udp_connections": row.connections_udp,
            "cpu_usage_pct": row.last_cpu,
            "memory_usage_pct": self._used_pct(row.last_ram, row.last_ram_total or row.mem_total),
            "os_name": self._truncate(row.os, 128),
            "kernel_version": self._truncate(row.kernel_version, 128),
            "architecture": self._truncate(row.arch, 32),
            "virtualization": self._truncate(row.virtualization, 64),
        }
        for key, value in optional_values.items():
            if value is not None:
                values[key] = value
        if keep_draft and self._status_value(node.status) not in {NodeStatus.HEALTHY.value, NodeStatus.ENABLED.value, NodeStatus.DEGRADED.value}:
            values["status"] = NodeStatus.DRAFT
        if values:
            await self.node_repo.update_by_node_id(node.node_id, values)

    async def _sync_latest_metrics(self, node_id: str, row: KomariClientRow, *, keep_draft: bool) -> None:
        node = await self.node_repo.get_by_node_id(node_id)
        if not node:
            return
        status = self._status_value(node.status)
        if keep_draft:
            return
        memory_pct = self._used_pct(row.last_ram, row.last_ram_total or row.mem_total)
        heartbeat = NodeHeartbeatUpdate(
            rtt_ms=1.0,
            packet_loss_pct=0.0,
            cpu_usage_pct=row.last_cpu,
            memory_usage_pct=memory_pct,
            ip_address=self._best_ip(row),
            region=self._normalize_region(row.region),
            cpu_cores=row.cpu_cores,
            cpu_name=self._truncate(row.cpu_name, 128),
            memory_total_mb=self._bytes_to_mb(row.mem_total or row.last_ram_total),
            disk_total_gb=self._bytes_to_gb(row.disk_total or row.last_disk_total),
            disk_used_pct=self._used_pct(row.last_disk, row.last_disk_total),
            load1=row.last_load,
            tcp_connections=row.connections,
            udp_connections=row.connections_udp,
            os_name=self._truncate(row.os, 128),
            kernel_version=self._truncate(row.kernel_version, 128),
            architecture=self._truncate(row.arch, 32),
            virtualization=self._truncate(row.virtualization, 64),
            agent_version=f"komari-{row.version}" if row.version else "komari-import",
        )
        await self.node_service.process_heartbeat(node_id, heartbeat)

    async def _find_existing(self, row: KomariClientRow, *, allow_name_match: bool) -> Optional[NodeORM]:
        ip = self._best_ip(row)
        if ip:
            existing = await self.node_repo.get_by_ip_address(ip)
            if existing:
                return existing
        if not allow_name_match or not row.name:
            return None
        matches = await self.node_repo.list(filters={"name": row.name}, limit=2)
        if len(matches) != 1:
            return None
        candidate = matches[0]
        if candidate.last_heartbeat_at is not None or self._status_value(candidate.status) != NodeStatus.DRAFT.value:
            return None
        return candidate

    def _may_replace_ip(
        self,
        node: NodeORM,
        row: KomariClientRow,
        *,
        node_id: str,
        allow_name_match: bool,
    ) -> bool:
        if node.node_id == node_id or f"komari_uuid={row.uuid}" in (node.tags or ""):
            return True
        return bool(
            allow_name_match
            and row.name
            and node.name == row.name
            and node.last_heartbeat_at is None
            and self._status_value(node.status) == NodeStatus.DRAFT.value
        )

    async def _log_import_event(self, source_name: str, total: int, created: int, updated: int, errors: int) -> None:
        await self.event_repo.create(
            event_id=f"evt_komari_{datetime.utcnow().strftime('%Y%m%d%H%M%S%f')}",
            event_type=EventType.NODE_STATUS_CHANGE,
            severity=EventSeverity.INFO if errors == 0 else EventSeverity.WARNING,
            source="komari-import",
            payload_json=json.dumps(
                {"source": source_name, "total": total, "created": created, "updated": updated, "errors": errors},
                ensure_ascii=False,
            ),
        )

    def _row_from_mapping(self, data: dict[str, Any]) -> KomariClientRow:
        return KomariClientRow(
            uuid=str(data.get("uuid") or ""),
            name=str(data.get("name") or data.get("uuid") or ""),
            ipv4=self._clean_ip(data.get("ipv4")),
            ipv6=self._clean_ip(data.get("ipv6")),
            region=data.get("region"),
            os=data.get("os"),
            kernel_version=data.get("kernel_version"),
            arch=data.get("arch") or data.get("architecture"),
            virtualization=data.get("virtualization"),
            cpu_name=data.get("cpu_name"),
            cpu_cores=self._int_or_none(data.get("cpu_cores")),
            mem_total=self._int_or_none(data.get("mem_total")),
            disk_total=self._int_or_none(data.get("disk_total")),
            version=data.get("version"),
            node_group=data.get("node_group") or data.get("group"),
            tags=data.get("tags"),
            remark=data.get("remark"),
            public_remark=data.get("public_remark"),
            hidden=self._bool_or_none(data.get("hidden")),
            weight=self._int_or_none(data.get("weight")),
            price=self._float_or_none(data.get("price")),
            billing_cycle=self._int_or_none(data.get("billing_cycle")),
            auto_renewal=self._bool_or_none(data.get("auto_renewal")),
            currency=self._str_or_none(data.get("currency")),
            traffic_limit=self._int_or_none(data.get("traffic_limit")),
            traffic_limit_type=self._str_or_none(data.get("traffic_limit_type")),
            expired_at=self._str_or_none(data.get("expired_at")),
            last_seen=self._str_or_none(data.get("last_seen")),
            last_cpu=self._float_or_none(data.get("last_cpu")),
            last_ram=self._int_or_none(data.get("last_ram")),
            last_ram_total=self._int_or_none(data.get("last_ram_total")),
            last_disk=self._int_or_none(data.get("last_disk")),
            last_disk_total=self._int_or_none(data.get("last_disk_total")),
            last_load=self._float_or_none(data.get("last_load")),
            connections=self._int_or_none(data.get("connections")),
            connections_udp=self._int_or_none(data.get("connections_udp")),
        )

    def _merge_tags(self, existing: Optional[str], row: KomariClientRow, *, source_name: str) -> str:
        note = self._import_note(row)
        billing = self._billing_label(row)
        managed_prefixes = (
            "komari_",
            "source=komari",
            "migration_source=komari",
            "group=",
            "expired_at=",
            "last_seen=",
            "legacy_billing=",
            "legacy_ipv6=",
            "legacy_version=",
            "auto_renewal=",
            "traffic_limit_bytes=",
            "traffic_limit_type=",
        )
        parts: list[str] = []
        for part in (existing or "").split(";"):
            value = part.strip()
            if note and value.startswith("legacy_note="):
                continue
            if value and not value.startswith(managed_prefixes):
                parts.append(value)
        additions = [
            f"source={self._tag_text(source_name)}",
            f"migration_source={self._tag_text(source_name)}",
            f"komari_uuid={row.uuid}",
        ]
        if row.node_group:
            additions.append(f"group={self._tag_text(row.node_group)}")
        if row.tags:
            additions.append(f"komari_tags={self._tag_text(row.tags)}")
        if note:
            additions.append(f"legacy_note={note}")
        if billing:
            additions.append(f"legacy_billing={billing}")
        if row.ipv6:
            additions.append(f"legacy_ipv6={row.ipv6}")
        if row.version:
            additions.append(f"legacy_version={self._tag_text(row.version)}")
        expired_at = self._date_value(row.expired_at)
        if expired_at:
            additions.append(f"expired_at={expired_at}")
        if row.last_seen:
            additions.append(f"last_seen={self._tag_text(row.last_seen)}")
        if row.auto_renewal is not None:
            additions.append(f"auto_renewal={'true' if row.auto_renewal else 'false'}")
        if row.traffic_limit:
            additions.append(f"traffic_limit_bytes={row.traffic_limit}")
            additions.append(f"traffic_limit_type={self._tag_text(row.traffic_limit_type or 'max')}")
        if row.weight is not None:
            additions.append(f"komari_weight={row.weight}")
        for part in additions:
            if part not in parts:
                parts.append(part)
        return " ; ".join(parts)

    def _import_note(self, row: KomariClientRow) -> str:
        values: list[str] = []
        for value in (row.remark, row.public_remark):
            text = self._tag_text(value)
            if text and text not in values:
                values.append(text)
        return " / ".join(values)

    def _billing_label(self, row: KomariClientRow) -> str:
        if row.price is None and row.billing_cycle is None:
            return ""
        price = f"{row.price:g} {self._tag_text(row.currency)}".strip() if row.price is not None else ""
        cycle = f"{row.billing_cycle} 天" if row.billing_cycle and row.billing_cycle > 0 else ""
        label = " / ".join(value for value in (price, cycle) if value)
        if row.auto_renewal:
            label = f"{label} · 自动续费" if label else "自动续费"
        return label

    def _date_value(self, value: Optional[str]) -> str:
        if not value:
            return ""
        match = re.match(r"^(\d{4}-\d{2}-\d{2})", str(value).strip())
        return match.group(1) if match else self._tag_text(value)

    def _tag_text(self, value: Any) -> str:
        if value in (None, ""):
            return ""
        return re.sub(r"\s+", " ", str(value).replace(";", ",")).strip()

    def _best_ip(self, row: KomariClientRow) -> Optional[str]:
        return row.ipv4 or row.ipv6

    def _normalize_region(self, value: Optional[str]) -> str:
        if not value:
            return "--"
        raw = str(value).strip()
        if raw in FLAG_REGIONS:
            return FLAG_REGIONS[raw]
        normalized = re.sub(r"[^A-Za-z0-9_-]", "", raw).upper()
        return normalized[:16] or "--"

    def _clean_ip(self, value: Any) -> Optional[str]:
        if value is None:
            return None
        raw = str(value).strip()
        if not raw:
            return None
        try:
            ipaddress.ip_address(raw)
        except ValueError:
            return None
        return raw

    def _bytes_to_mb(self, value: Optional[int]) -> Optional[int]:
        if value is None:
            return None
        return int(round(value / 1024 / 1024))

    def _bytes_to_gb(self, value: Optional[int]) -> Optional[float]:
        if value is None:
            return None
        return round(value / 1024 / 1024 / 1024, 2)

    def _used_pct(self, used: Optional[int], total: Optional[int]) -> Optional[float]:
        if used is None or total is None or total <= 0:
            return None
        return round(used * 100 / total, 2)

    def _status_value(self, status: NodeStatus | str) -> str:
        return status.value if isinstance(status, NodeStatus) else str(status)

    def _truncate(self, value: Optional[str], limit: int) -> Optional[str]:
        if value is None:
            return None
        text = str(value)
        return text[:limit]

    def _int_or_none(self, value: Any) -> Optional[int]:
        if value in (None, ""):
            return None
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None

    def _float_or_none(self, value: Any) -> Optional[float]:
        if value in (None, ""):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _bool_or_none(self, value: Any) -> Optional[bool]:
        if value is None:
            return None
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return None

    def _str_or_none(self, value: Any) -> Optional[str]:
        if value in (None, ""):
            return None
        return str(value)

    @staticmethod
    def node_id_for_uuid(uuid_value: str) -> str:
        return f"komari-{uuid_value.split('-', 1)[0].lower()}"


KOMARI_CLIENTS_QUERY = """
with latest as (
  select client, max(time) as last_seen from records group by client
), latest_record as (
  select r.client, r.time, r.cpu, r.ram, r.ram_total, r.disk, r.disk_total,
         r.load, r.connections, r.connections_udp
  from records r join latest l on r.client = l.client and r.time = l.last_seen
)
select
  c.uuid,
  c.name,
  c.ipv4,
  c.ipv6,
  c.region,
  c.os,
  c.kernel_version,
  c.arch,
  c.virtualization,
  c.cpu_name,
  c.cpu_cores,
  c.mem_total,
  c.disk_total,
  c.version,
  c.'group' as node_group,
  c.tags,
  c.remark,
  c.public_remark,
  c.hidden,
  c.weight,
  c.price,
  c.billing_cycle,
  c.auto_renewal,
  c.currency,
  c.traffic_limit,
  c.traffic_limit_type,
  c.expired_at,
  l.last_seen,
  lr.cpu as last_cpu,
  lr.ram as last_ram,
  lr.ram_total as last_ram_total,
  lr.disk as last_disk,
  lr.disk_total as last_disk_total,
  lr.load as last_load,
  lr.connections,
  lr.connections_udp
from clients c
left join latest l on l.client = c.uuid
left join latest_record lr on lr.client = c.uuid
order by c.name;
"""
