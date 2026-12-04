#!/usr/bin/env python3
"""Import the six node records embedded in the original frontend prototype."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database_transport import asyncpg_engine_configuration
from app.core.enums import EventType, NodeStatus
from app.models.event import EventORM
from app.models.node import NodeORM
from app.core.node_credentials import NodeCredentialManager
from app.models.resource_pool import NodeCapabilityORM


EXPECTED_REVISION = "20260714_0006"
SOURCE = "legacy-frontend-v1"


@dataclass(frozen=True, slots=True)
class LegacyNode:
    node_id: str
    name: str
    ipv4: str
    region: str
    note: str
    legacy_online: bool
    cpu_cores: int
    cpu_usage_pct: float
    memory_total_mb: int
    memory_usage_pct: float
    disk_total_gb: float
    disk_usage_pct: float
    load1: Optional[float]
    load5: Optional[float]
    load15: Optional[float]
    expires_at: str
    bandwidth_mbps: Optional[float] = None
    ipv6: Optional[str] = None
    billing: Optional[str] = None
    role_hint: str = "compute"
    legacy_version: str = "1.1.93"


LEGACY_NODES = (
    LegacyNode(
        node_id="legacy-ui-synology",
        name="群晖",
        ipv4="222.76.188.182",
        ipv6="240e:379:220d:5510::714",
        region="CN",
        note="NAS 存储",
        legacy_online=True,
        cpu_cores=4,
        cpu_usage_pct=23,
        memory_total_mb=8 * 1024,
        memory_usage_pct=45,
        disk_total_gb=2 * 1024,
        disk_usage_pct=62,
        load1=0.15,
        load5=0.08,
        load15=0.05,
        expires_at="2025-10-01",
        role_hint="storage",
    ),
    LegacyNode(
        node_id="legacy-ui-hk-happy-lv2",
        name="香港 Happy Lv2",
        ipv4="82.158.88.113",
        region="HK",
        note="20Mbps sadidc.com",
        billing="¥88.88/年",
        legacy_online=True,
        cpu_cores=2,
        cpu_usage_pct=78,
        memory_total_mb=2 * 1024,
        memory_usage_pct=89,
        disk_total_gb=50,
        disk_usage_pct=41,
        load1=1.85,
        load5=0.95,
        load15=0.72,
        expires_at="2025-09-01",
        bandwidth_mbps=20,
    ),
    LegacyNode(
        node_id="legacy-ui-jp-aki-1h1g",
        name="日本 AKi 1H1G",
        ipv4="156.231.115.247",
        region="JP",
        note="1000Mbps akile.io",
        legacy_online=True,
        cpu_cores=1,
        cpu_usage_pct=15,
        memory_total_mb=1024,
        memory_usage_pct=33,
        disk_total_gb=20,
        disk_usage_pct=28,
        load1=0.05,
        load5=0.03,
        load15=0.01,
        expires_at="2026-02-15",
        bandwidth_mbps=1000,
    ),
    LegacyNode(
        node_id="legacy-ui-us-sad-8h8g",
        name="美国 Sad 8H8G",
        ipv4="154.40.43.33",
        region="US",
        note="200Mbps sadcloud",
        legacy_online=False,
        cpu_cores=8,
        cpu_usage_pct=0,
        memory_total_mb=8 * 1024,
        memory_usage_pct=0,
        disk_total_gb=200,
        disk_usage_pct=0,
        load1=None,
        load5=None,
        load15=None,
        expires_at="2025-08-20",
        bandwidth_mbps=200,
    ),
    LegacyNode(
        node_id="legacy-ui-kr-seoul-bgp",
        name="韩国 Seoul BGP",
        ipv4="185.214.103.241",
        region="KR",
        note="150Mbps",
        legacy_online=True,
        cpu_cores=4,
        cpu_usage_pct=91,
        memory_total_mb=4 * 1024,
        memory_usage_pct=96,
        disk_total_gb=100,
        disk_usage_pct=85,
        load1=3.21,
        load5=2.88,
        load15=2.50,
        expires_at="2025-07-05",
        bandwidth_mbps=150,
    ),
    LegacyNode(
        node_id="legacy-ui-gb-veloxmedia",
        name="英国 VeloxMedia",
        ipv4="185.90.62.6",
        ipv6="2a06:7e00:...",
        region="GB",
        note="5Gbps 伦敦机房",
        legacy_online=True,
        cpu_cores=6,
        cpu_usage_pct=42,
        memory_total_mb=16 * 1024,
        memory_usage_pct=58,
        disk_total_gb=500,
        disk_usage_pct=35,
        load1=0.45,
        load5=0.38,
        load15=0.30,
        expires_at="2028-03-01",
        bandwidth_mbps=5000,
    ),
)


@dataclass(slots=True)
class ImportResult:
    mode: str
    nodes_created: int = 0
    nodes_unchanged: int = 0
    capabilities_created: int = 0
    capabilities_unchanged: int = 0
    conflicts: list[str] | None = None

    def __post_init__(self) -> None:
        if self.conflicts is None:
            self.conflicts = []


def _database_url() -> str:
    url = os.environ.get("VPSAGG_MIGRATION_DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("VPSAGG_MIGRATION_DATABASE_URL is required")
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return url


def _tag_map(raw: Optional[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for part in (raw or "").split(";"):
        key, separator, value = part.strip().partition("=")
        if separator and key.strip():
            result[key.strip()] = value.strip()
    return result


def _legacy_tags(node: LegacyNode) -> str:
    values = {
        "source": SOURCE,
        "migration_source": SOURCE,
        "legacy_status": "online" if node.legacy_online else "offline",
        "legacy_note": node.note,
        "legacy_version": node.legacy_version,
        "expired_at": node.expires_at,
    }
    if node.ipv6:
        values["legacy_ipv6"] = node.ipv6
    if node.billing:
        values["legacy_billing"] = node.billing
    return " ; ".join(f"{key}={value}" for key, value in values.items())


def _capability_specs(node: LegacyNode) -> list[dict[str, Any]]:
    common = {"enabled": False, "source": SOURCE, "observed_at": None}
    specs = [
        {
            **common,
            "capability_type": "compute",
            "capability_key": "cpu",
            "capacity_value": float(node.cpu_cores),
            "available_value": None,
            "unit": "cores",
            "attributes": {
                "snapshot_usage_pct": node.cpu_usage_pct,
                "snapshot_load1": node.load1,
                "stale_snapshot": True,
            },
        },
        {
            **common,
            "capability_type": "compute",
            "capability_key": "memory",
            "capacity_value": float(node.memory_total_mb),
            "available_value": None,
            "unit": "MiB",
            "attributes": {
                "snapshot_usage_pct": node.memory_usage_pct,
                "stale_snapshot": True,
            },
        },
        {
            **common,
            "capability_type": "storage",
            "capability_key": "root",
            "capacity_value": float(node.disk_total_gb),
            "available_value": None,
            "unit": "GiB",
            "attributes": {
                "snapshot_usage_pct": node.disk_usage_pct,
                "stale_snapshot": True,
            },
        },
        {
            **common,
            "capability_type": "custom",
            "capability_key": "legacy-metadata",
            "capacity_value": None,
            "available_value": None,
            "unit": None,
            "attributes": {
                "note": node.note,
                "ipv6": node.ipv6,
                "expires_at": node.expires_at,
                "billing": node.billing,
                "legacy_status": "online" if node.legacy_online else "offline",
                "legacy_version": node.legacy_version,
            },
        },
    ]
    if node.bandwidth_mbps is not None:
        specs.append(
            {
                **common,
                "capability_type": "egress",
                "capability_key": "network",
                "capacity_value": float(node.bandwidth_mbps),
                "available_value": None,
                "unit": "Mbps",
                "attributes": {"stale_snapshot": True},
            }
        )
    return specs


async def _verify_revision(session: AsyncSession) -> None:
    revision = await session.scalar(text("SELECT version_num FROM alembic_version"))
    if revision != EXPECTED_REVISION:
        raise RuntimeError(
            f"database revision must be {EXPECTED_REVISION}; found {revision or 'unversioned'}"
        )


async def _import_node(
    session: AsyncSession,
    legacy: LegacyNode,
    result: ImportResult,
) -> None:
    existing = await session.scalar(select(NodeORM).where(NodeORM.node_id == legacy.node_id))
    if existing is not None:
        if _tag_map(existing.tags).get("migration_source") != SOURCE:
            result.conflicts.append(f"node_id:{legacy.node_id}")
            return
        result.nodes_unchanged += 1
        node = existing
    else:
        same_ip = await session.scalar(select(NodeORM).where(NodeORM.ip_address == legacy.ipv4))
        if same_ip is not None:
            result.conflicts.append(f"ip_address:{legacy.ipv4}")
            return
        credential = NodeCredentialManager().next_material(legacy.node_id)
        node = NodeORM(
            node_id=legacy.node_id,
            name=legacy.name,
            ip_address=legacy.ipv4,
            region=legacy.region,
            status=NodeStatus.DRAFT,
            access_token_hash=credential.token_hash,
            access_token_prefix=credential.token_prefix,
            access_token_version=credential.version,
            cpu_usage_pct=legacy.cpu_usage_pct,
            memory_usage_pct=legacy.memory_usage_pct,
            cpu_cores=legacy.cpu_cores,
            memory_total_mb=legacy.memory_total_mb,
            disk_total_gb=legacy.disk_total_gb,
            disk_used_pct=legacy.disk_usage_pct,
            load1=legacy.load1,
            load5=legacy.load5,
            load15=legacy.load15,
            role="worker",
            roles=legacy.role_hint,
            priority=0,
            tags=_legacy_tags(legacy),
        )
        session.add(node)
        await session.flush()
        result.nodes_created += 1

    for spec in _capability_specs(legacy):
        existing_capability = await session.scalar(
            select(NodeCapabilityORM).where(
                NodeCapabilityORM.node_id == node.node_id,
                NodeCapabilityORM.capability_type == spec["capability_type"],
                NodeCapabilityORM.capability_key == spec["capability_key"],
            )
        )
        if existing_capability is not None:
            if existing_capability.source != SOURCE:
                result.conflicts.append(
                    f"capability:{node.node_id}:{spec['capability_type']}:{spec['capability_key']}"
                )
            else:
                result.capabilities_unchanged += 1
            continue
        session.add(
            NodeCapabilityORM(
                node_id=node.node_id,
                capability_type=spec["capability_type"],
                capability_key=spec["capability_key"],
                capacity_value=spec["capacity_value"],
                available_value=spec["available_value"],
                unit=spec["unit"],
                enabled=spec["enabled"],
                source=spec["source"],
                attributes_json=json.dumps(
                    spec["attributes"], ensure_ascii=False, sort_keys=True, separators=(",", ":")
                ),
                observed_at=spec["observed_at"],
            )
        )
        result.capabilities_created += 1


async def _run(apply: bool) -> ImportResult:
    engine_url, transport_options = asyncpg_engine_configuration(_database_url())
    engine = create_async_engine(
        engine_url,
        pool_pre_ping=True,
        **transport_options,
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    result = ImportResult(mode="apply" if apply else "dry-run")
    try:
        async with session_factory() as session:
            await _verify_revision(session)
            for legacy in LEGACY_NODES:
                await _import_node(session, legacy, result)
            await session.flush()

            if result.conflicts:
                await session.rollback()
                return result

            if apply:
                if result.nodes_created or result.capabilities_created:
                    session.add(
                        EventORM(
                            event_id=f"evt_legacy_import_{uuid.uuid4().hex[:12]}",
                            event_type=EventType.NODE_STATUS_CHANGE,
                            source="legacy-import",
                            severity="info",
                            payload_json=json.dumps(
                                {
                                    "source": SOURCE,
                                    "nodes_created": result.nodes_created,
                                    "capabilities_created": result.capabilities_created,
                                },
                                ensure_ascii=False,
                            ),
                        )
                    )
                await session.commit()
            else:
                await session.rollback()
    finally:
        await engine.dispose()
    return result


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import the six static node records from the original frontend"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="commit the import; without this flag the transaction is rolled back",
    )
    args = parser.parse_args()
    result = asyncio.run(_run(args.apply))
    print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
    return 2 if result.conflicts else 0


if __name__ == "__main__":
    raise SystemExit(main())
