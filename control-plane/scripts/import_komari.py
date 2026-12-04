#!/usr/bin/env python3
"""Import a read-only Komari SQLite/JSON export into VPSAggregation nodes."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.db import async_session_factory, engine, prepare_database
from app.repositories.event_repo import EventRepository
from app.repositories.node_repo import NodeRepository
from app.services.komari_import_service import KomariImportService


async def run() -> int:
    parser = argparse.ArgumentParser(description="Read-only Komari client import")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--sqlite", help="Path to Komari SQLite database")
    source.add_argument("--json", help="Path to exported Komari client JSON")
    parser.add_argument("--source-name", default="komari", help="Tag source name")
    parser.add_argument("--no-keep-draft", action="store_true", help="Allow imported metrics to mark nodes online")
    parser.add_argument("--no-sync-metrics", action="store_true", help="Only create/update metadata")
    parser.add_argument("--apply", action="store_true", help="Commit changes; default is a rollback-only dry run")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON result")
    args = parser.parse_args()

    await prepare_database()
    async with async_session_factory() as session:
        service = KomariImportService(NodeRepository(session), EventRepository(session))
        rows = service.read_sqlite(args.sqlite) if args.sqlite else service.read_json(args.json)
        result = await service.import_rows(
            rows,
            source_name=args.source_name,
            keep_draft=not args.no_keep_draft,
            sync_metrics=not args.no_sync_metrics,
        )
        result["mode"] = "apply" if args.apply else "dry-run"
        if args.apply and not result.get("errors"):
            await session.commit()
        else:
            await session.rollback()
    await engine.dispose()
    print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
    return 1 if result.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
