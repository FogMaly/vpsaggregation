"""Sync the existing 24 FinalShell nodes into the local SQLite controller."""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


NAS = "fs-cn-synology-sa6400"
CN_RELAY = "fs-cn-ct-189"
WEST = {
    "fs-us-sad-86": 200,
    "fs-us-sad-33": 200,
    "fs-uk-velox-unlim": 1000,
    "fs-uk-velox-amd": 1000,
    "fs-us-2c2g-15": 300,
    "fs-us-ccr-1111": 500,
}
ASIA = {
    "fs-jp-aki-1g": 1000,
    "fs-jp-rfc-19": 500,
    "fs-jp-rfc-20": 500,
    "fs-kr-seoul-bgp": 500,
    "fs-vn-200m": 200,
}
CN_PENDING = {
    "fs-cn-lanyun-4090", "fs-cn-mianhuatang", "fs-cn-shangxin", "fs-xm-lianhua", "fs-xm-openwrt",
}
OVERSEAS_PENDING = {
    "fs-jp-rfc-41", "fs-nl-delux", "fs-sg-isif", "fs-us-bgp-plus", "fs-us-cc-191", "fs-us-cc-70",
}
POOLS = (
    ("pool-fs-west-egress", "欧美大带宽数据出口池", "egress", tuple(WEST), "欧美数据节点，用于出站传输"),
    ("pool-fs-asia-egress", "亚太低延迟数据出口池", "egress", tuple(ASIA), "亚太海外数据节点，用于出站传输"),
    ("pool-fs-cn-relay", "中国境内入站中继池", "relay", (CN_RELAY,), "仅用于境内入站和私网回传"),
    ("pool-fs-nas-storage", "群晖核心存储池", "storage", (NAS,), "厦门群晖 SA6400，仅接收落盘"),
)


def configure(db: sqlite3.Connection, now: str) -> None:
    overseas = set(WEST) | set(ASIA) | OVERSEAS_PENDING
    mainland = {NAS, CN_RELAY} | CN_PENDING
    inventory = dict(db.execute("SELECT node_id, upper(trim(region)) FROM nodes"))
    missing = (overseas | mainland) - inventory.keys()
    wrong_region = {node for node in mainland if inventory.get(node) != "CN"}
    wrong_region.update(node for node in overseas if inventory.get(node) in {"", "--", "CN", None})
    if missing or wrong_region:
        raise ValueError(f"Unexpected FinalShell inventory: missing={sorted(missing)}, region={sorted(wrong_region)}")

    for node_id in sorted(overseas | mainland):
        if node_id == NAS:
            role, roles, capabilities = "storage", "storage,nas,consumer", "storage,tailscale,wireguard"
            prohibited = ("compute", "egress")
        elif node_id in mainland:
            role, roles, capabilities = "ingress_only", "data,ingress_only,relay", "relay"
            prohibited = ("compute", "storage", "egress")
        else:
            role, roles, capabilities = "data", "data,provider,relay,egress", "relay,egress,http_range"
            prohibited = ("compute", "storage")

        db.execute(
            """UPDATE nodes SET role=?, roles=?, capabilities=?, updated_at=? WHERE node_id=?
               AND (role IS NOT ? OR roles IS NOT ? OR capabilities IS NOT ?)""",
            (role, roles, capabilities, now, node_id, role, roles, capabilities),
        )
        placeholders = ",".join("?" for _ in prohibited)
        db.execute(
            f"""UPDATE node_capabilities SET enabled=0, updated_at=?
                 WHERE node_id=? AND enabled=1 AND capability_type IN ({placeholders})""",
            (now, node_id, *prohibited),
        )
        db.execute(
            f"""UPDATE resource_pool_members SET enabled=0, updated_at=? WHERE node_id=? AND enabled=1
                 AND pool_id IN (SELECT pool_id FROM resource_pools WHERE pool_type IN ({placeholders}))""",
            (now, node_id, *prohibited),
        )

    for pool_id, name, kind, members, description in POOLS:
        existing = db.execute("SELECT pool_id FROM resource_pools WHERE name=?", (name,)).fetchone()
        if existing:
            pool_id = existing[0]
        db.execute(
            """INSERT INTO resource_pools (pool_id,name,pool_type,description,enabled,scheduling_weight,created_at,updated_at)
               VALUES (?,?,?,?,1,100,?,?) ON CONFLICT (pool_id) DO UPDATE SET
               name=excluded.name, pool_type=excluded.pool_type, description=excluded.description,
               enabled=1, updated_at=excluded.updated_at
               WHERE name IS NOT excluded.name OR pool_type IS NOT excluded.pool_type
                  OR description IS NOT excluded.description OR enabled IS NOT 1""",
            (pool_id, name, kind, description, now, now),
        )
        placeholders = ",".join("?" for _ in members)
        db.execute(
            f"UPDATE resource_pool_members SET enabled=0, updated_at=? WHERE pool_id=? AND enabled=1 AND node_id NOT IN ({placeholders})",
            (now, pool_id, *members),
        )
        db.executemany(
            """INSERT INTO resource_pool_members (pool_id,node_id,priority,allocation_ratio,enabled,created_at,updated_at)
               VALUES (?,?,0,1,1,?,?) ON CONFLICT (pool_id,node_id) DO UPDATE SET
               enabled=1, allocation_ratio=1, updated_at=excluded.updated_at
               WHERE enabled IS NOT 1 OR allocation_ratio <= 0""",
            ((pool_id, node_id, now, now) for node_id in members),
        )

    capabilities = [(node, "egress", "bandwidth", speed, "Mbps", {"egress_allowed": True})
                    for node, speed in (WEST | ASIA).items()]
    capabilities += [(CN_RELAY, "relay", "bandwidth", None, "Mbps", {"egress_allowed": False}),
                     (NAS, "storage", "volume1", 884.1, "GiB", {"path": "/volume1", "egress_allowed": False})]
    db.executemany(
        """INSERT INTO node_capabilities
           (node_id,capability_type,capability_key,capacity_value,unit,enabled,source,attributes_json,created_at,updated_at)
           VALUES (?,?,?,?,?,1,'finalshell-inventory',?,?,?) ON CONFLICT (node_id,capability_type,capability_key) DO NOTHING""",
        ((*values, json.dumps(attrs), now, now) for *values, attrs in capabilities),
    )

    db.execute(
        """INSERT INTO storage_connectors (connector_id,name,kind,endpoint_url,region,node_id,enabled,verify_tls,
               egress_allow_cidrs_json,egress_allow_hostnames_json,status,metadata_json,created_at,updated_at)
           VALUES ('conn-fs-synology-sa6400','厦门群晖 SA6400','webdav','https://100.120.115.91:5006','CN',?,0,1,
               '["100.120.115.91/32"]','[]','disabled',?, ?, ?) ON CONFLICT DO NOTHING""",
        (NAS, json.dumps({"filesystem_path": "/volume1", "configuration_pending": True}), now, now),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path(__file__).resolve().parents[1] / ".local-dev.db")
    path = parser.parse_args().database.resolve(strict=True)
    if path.name != ".local-dev.db":
        parser.error("this command only accepts a local .local-dev.db database")

    now = datetime.now(timezone.utc)
    backup_path = path.with_name(f".local-dev.before-finalshell-{now:%Y%m%dT%H%M%S%fZ}.db")
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        configure(db, now.replace(tzinfo=None).isoformat(sep=" "))
        if db.total_changes:
            with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as source, sqlite3.connect(backup_path) as backup:
                source.backup(backup)
            print(f"Backup: {backup_path}")
        db.commit()
        print(f"FinalShell local database synchronized ({db.total_changes} changed rows)")


if __name__ == "__main__":
    main()
