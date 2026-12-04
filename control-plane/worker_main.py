#!/usr/bin/env python3
"""Standalone durable-worker entry point.

The current registry still contains the existing reconciliation workers. They
remain single-owner unless their implementation uses a distributed lease;
moving them to this process removes their dependency on an HTTP worker's
startup lifecycle while keeping the existing all-in-one development mode.
"""
from __future__ import annotations

import asyncio
import logging
import signal

from app.core.cache import CacheClient
from app.core.config import settings, validate_runtime_security
from app.core.db import close_db, prepare_database
from app.workers import WorkerManager


logger = logging.getLogger(__name__)


async def run() -> None:
    validate_runtime_security()
    await prepare_database()
    manager = WorkerManager(process_count=1)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, stop_event.set)
        except NotImplementedError:
            logger.debug("signal handlers unavailable for %s", signum)

    if not await manager.start():
        raise RuntimeError(f"worker manager did not start: {manager.status()}")
    try:
        await stop_event.wait()
    finally:
        await manager.stop()
        await CacheClient.close()
        await close_db()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
