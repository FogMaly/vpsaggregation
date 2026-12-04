#!/usr/bin/env python3
"""Classify existing nodes into initial resource capabilities and pools."""
from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.db import async_session_factory, engine, prepare_database
from app.models.node import NodeORM
from app.models.resource_pool import NodeCapabilityORM, ResourcePoolMemberORM
from app.repositories.node_repo import NodeRepository
from app.repositories.resource_pool_repo import (
    NodeCapabilityRepository,
    ResourcePoolMemberRepository,
    ResourcePoolRepository,
)


SOURCE = "auto-classifier-v1"
MANAGED_SOURCES = {SOURCE, "legacy-frontend-v1", "onboarding-selection"}
FIVE_TIB_BYTES = 5 * 1024**4
COMPUTE_MIN_CORES = 4
COMPUTE_MIN_MEMORY_MB = 4 * 1024
STORAGE_MIN_GB = 80

POOL_DEFINITIONS = {
    "compute": ("pool_auto_compute", "自动算力池", "按 CPU 和内存自动筛选的计算节点"),
    "storage": ("pool_auto_storage", "自动存储池", "按磁盘容量或 NAS 标记自动筛选的存储节点"),
    "egress": ("pool_auto_egress", "自动出口池", "具备公网地址的已接入节点"),
    "relay": ("pool_auto_relay", "自动中继池", "无限流量或月流量额度超过 5 TiB 的节点"),
}


@dataclass(frozen=True)
class CapabilityPlan:
    capability_type: str
    capability_key: str
    capacity_value: Optional[float]
    available_value: Optional[float]
    unit: Optional[str]
    reason: str
    attributes: dict[str, Any]


def parse_tags(raw_tags: Optional[str]) -> dict[str, str]:
    metadata: dict[str, str] = {}
    for segment in (raw_tags or "").split(";"):
        key, separator, value = segment.partition("=")
        if separator and key.strip():
            metadata[key.strip()] = value.strip()
    return metadata


def advertised_bandwidth_mbps(node: NodeORM, existing: list[NodeCapabilityORM]) -> Optional[float]:
    candidates: list[float] = []
    if node.free_bandwidth_mbps and node.free_bandwidth_mbps > 0:
        candidates.append(float(node.free_bandwidth_mbps))
    for capability in existing:
        if capability.capability_type == "egress" and capability.capability_key == "network" and capability.capacity_value:
            unit = (capability.unit or "Mbps").lower()
            factor = 1000 if unit == "gbps" else 1
            candidates.append(float(capability.capacity_value) * factor)
    text = " ".join((node.name or "", parse_tags(node.tags).get("legacy_note", "")))
    for value, unit in re.findall(r"(?i)(\d+(?:\.\d+)?)\s*(g|m)bps", text):
        candidates.append(float(value) * (1000 if unit.lower() == "g" else 1))
    return max(candidates) if candidates else None


def is_public_ip(value: Optional[str]) -> bool:
    try:
        address = ipaddress.ip_address((value or "").strip())
    except ValueError:
        return False
    return not any((address.is_private, address.is_loopback, address.is_link_local, address.is_multicast, address.is_reserved))


def is_connected(node: NodeORM) -> bool:
    return str(node.status).lower() != "draft" and node.last_heartbeat_at is not None


def node_plans(node: NodeORM, existing: list[NodeCapabilityORM]) -> list[CapabilityPlan]:
    if not is_connected(node):
        return []

    tags = parse_tags(node.tags)
    note_text = " ".join((node.name or "", tags.get("legacy_note", ""), tags.get("komari_tags", ""))).lower()
    cpu_cores = int(node.cpu_cores or 0)
    memory_mb = int(node.memory_total_mb or 0)
    disk_gb = float(node.disk_total_gb or 0)
    is_nas = any(keyword in note_text for keyword in ("nas", "群晖", "synology", "存储"))
    legacy_storage = max(
        (float(item.capacity_value) for item in existing if item.capability_type == "storage" and item.capability_key == "root" and item.capacity_value),
        default=0,
    )
    storage_capacity = max(disk_gb, legacy_storage) if is_nas else disk_gb
    bandwidth_mbps = advertised_bandwidth_mbps(node, existing)
    traffic_limit = int(tags["traffic_limit_bytes"]) if tags.get("traffic_limit_bytes", "").isdigit() else None
    unlimited_traffic = traffic_limit is None or traffic_limit == 0
    plans: list[CapabilityPlan] = []

    if cpu_cores >= COMPUTE_MIN_CORES and memory_mb >= COMPUTE_MIN_MEMORY_MB and not is_nas:
        reason = f"{cpu_cores} 核 / {memory_mb / 1024:.1f} GiB，达到算力阈值"
        plans.extend([
            CapabilityPlan("compute", "cpu", cpu_cores, None, "cores", reason, {"resource_role": "compute"}),
            CapabilityPlan("compute", "memory", memory_mb, None, "MiB", reason, {"resource_role": "compute"}),
        ])

    if is_nas or storage_capacity >= STORAGE_MIN_GB:
        reason = "节点名称或备注明确标记为 NAS" if is_nas else f"磁盘 {storage_capacity:g} GiB，达到存储阈值"
        plans.append(CapabilityPlan(
            "storage", "root", storage_capacity or None, None, "GiB", reason,
            {"resource_role": "storage", "path": "/", "nas": is_nas},
        ))

    if is_public_ip(node.ip_address):
        reason = f"公网地址 {node.ip_address}"
        if bandwidth_mbps:
            reason += f"，标称带宽 {bandwidth_mbps:g} Mbps"
        plans.append(CapabilityPlan(
            "egress", "network", bandwidth_mbps, node.free_bandwidth_mbps or None, "Mbps", reason,
            {"resource_role": "egress", "direction": "egress", "public_ip": node.ip_address},
        ))

    if unlimited_traffic or traffic_limit > FIVE_TIB_BYTES:
        reason = "Komari 未设置流量上限，按无限流量候选处理" if unlimited_traffic else f"月流量额度 {traffic_limit / 1024**4:.1f} TiB，超过 5 TiB"
        plans.append(CapabilityPlan(
            "relay", "wireguard", None if unlimited_traffic else traffic_limit, None,
            None if unlimited_traffic else "bytes", reason,
            {
                "resource_role": "relay",
                "transport": "wireguard",
                "unlimited_traffic": unlimited_traffic,
                "traffic_limit_bytes": traffic_limit,
            },
        ))

    return plans


def priority_for(node: NodeORM, capability_type: str, plans: list[CapabilityPlan]) -> int:
    if capability_type == "compute":
        return min(1000, int(node.cpu_cores or 0) * 10 + int(node.memory_total_mb or 0) // 1024)
    if capability_type == "storage":
        plan = next(item for item in plans if item.capability_type == "storage")
        return min(1000, int(plan.capacity_value or 0))
    if capability_type == "egress":
        plan = next(item for item in plans if item.capability_type == "egress")
        return min(1000, int(plan.capacity_value or 1))
    tags = parse_tags(node.tags)
    limit = int(tags["traffic_limit_bytes"]) if tags.get("traffic_limit_bytes", "").isdigit() else 0
    return 1000 if not limit else min(999, int(limit / 1024**4 * 100))


async def run(apply: bool) -> dict[str, Any]:
    await prepare_database()
    async with async_session_factory() as session:
        node_repo = NodeRepository(session)
        pool_repo = ResourcePoolRepository(session)
        member_repo = ResourcePoolMemberRepository(session)
        capability_repo = NodeCapabilityRepository(session)
        nodes = list((await session.execute(select(NodeORM).order_by(NodeORM.name))).scalars())
        all_capabilities = list((await session.execute(select(NodeCapabilityORM))).scalars())
        existing_by_node: dict[str, list[NodeCapabilityORM]] = {}
        for capability in all_capabilities:
            existing_by_node.setdefault(capability.node_id, []).append(capability)

        result: dict[str, Any] = {"mode": "apply" if apply else "dry-run", "rules": {
            "compute": f">= {COMPUTE_MIN_CORES} cores and >= {COMPUTE_MIN_MEMORY_MB // 1024} GiB, excluding NAS",
            "storage": f">= {STORAGE_MIN_GB} GiB or NAS marker",
            "egress": "connected node with a public IP",
            "relay": "unlimited traffic or monthly quota > 5 TiB",
        }, "nodes": [], "counts": {key: 0 for key in POOL_DEFINITIONS}}

        pool_ids: dict[str, str] = {}
        if apply:
            for pool_type, (pool_id, name, description) in POOL_DEFINITIONS.items():
                pool = await pool_repo.get_by_pool_id(pool_id)
                if pool is None:
                    await pool_repo.create(
                        pool_id=pool_id,
                        name=name,
                        pool_type=pool_type,
                        description=description,
                        enabled=True,
                        scheduling_weight=100,
                        metadata_json=json.dumps({"managed_by": SOURCE}, ensure_ascii=False),
                    )
                pool_ids[pool_type] = pool_id

        for node in nodes:
            existing = existing_by_node.get(node.node_id, [])
            plans = node_plans(node, existing)
            selected_types = list(dict.fromkeys(plan.capability_type for plan in plans))
            selected_keys = {(plan.capability_type, plan.capability_key) for plan in plans}
            entry = {
                "node_id": node.node_id,
                "name": node.name,
                "connected": is_connected(node),
                "types": selected_types,
                "capabilities": [
                    {"key": f"{plan.capability_type}/{plan.capability_key}", "capacity": plan.capacity_value, "unit": plan.unit, "reason": plan.reason}
                    for plan in plans
                ],
            }
            result["nodes"].append(entry)
            for capability_type in selected_types:
                result["counts"][capability_type] += 1
            if not apply:
                continue

            for current in existing:
                if current.source == SOURCE and (current.capability_type, current.capability_key) not in selected_keys:
                    current.enabled = False
                    current.updated_at = datetime.utcnow()

            for plan in plans:
                current = next((item for item in existing if item.capability_type == plan.capability_type and item.capability_key == plan.capability_key), None)
                if current is not None and current.source not in MANAGED_SOURCES:
                    entry.setdefault("preserved_manual", []).append(f"{plan.capability_type}/{plan.capability_key}")
                    continue
                await capability_repo.upsert(node.node_id, plan.capability_type, plan.capability_key, {
                    "capacity_value": plan.capacity_value,
                    "available_value": plan.available_value,
                    "unit": plan.unit,
                    "enabled": True,
                    "source": SOURCE,
                    "attributes_json": json.dumps({
                        **plan.attributes,
                        "classification_reason": plan.reason,
                        "configured_from": "existing-node-inventory",
                    }, ensure_ascii=False, separators=(",", ":")),
                    "observed_at": node.last_heartbeat_at or datetime.utcnow(),
                })

            preserved_types = [
                item.capability_type
                for item in existing
                if item.enabled and item.source not in MANAGED_SOURCES
            ]
            effective_types = list(dict.fromkeys([*selected_types, *preserved_types]))
            roles = ["worker", *effective_types]
            await node_repo.update_by_node_id(node.node_id, {
                "roles": ",".join(roles),
                "capabilities": ",".join(effective_types),
            })
            for capability_type, pool_id in pool_ids.items():
                selected = capability_type in selected_types
                membership = await member_repo.get_membership(pool_id, node.node_id)
                if selected or membership is not None:
                    await member_repo.upsert(pool_id, node.node_id, {
                        "priority": priority_for(node, capability_type, plans) if selected else membership.priority,
                        "allocation_ratio": 1.0 if selected else membership.allocation_ratio,
                        "enabled": selected,
                        "metadata_json": json.dumps({"managed_by": SOURCE}, ensure_ascii=False),
                    })

        if apply:
            await session.commit()
        else:
            await session.rollback()
        return result


async def main() -> int:
    parser = argparse.ArgumentParser(description="Classify existing nodes into resource capabilities")
    parser.add_argument("--apply", action="store_true", help="Commit changes; default is a rollback-only preview")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON")
    args = parser.parse_args()
    try:
        result = await run(args.apply)
        print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
