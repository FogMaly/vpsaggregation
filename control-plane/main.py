#!/usr/bin/env python3
"""
Entrypoint for VPS Aggregation Control Plane.
"""
from __future__ import annotations

import uvicorn

from app.api import create_app
from app.api.routes.agent_distribution import freeze_agent_bundle
from app.core.cache import CacheClient
from app.core.config import settings, validate_runtime_security
from app.core.db import close_db, prepare_database
from app.workers import WorkerManager

app = create_app()
worker_manager = (
    WorkerManager.from_application_settings()
    if settings.api.process_role in {"all", "worker"}
    else None
)


@app.on_event("startup")
async def startup():
    """Initialize persistent dependencies and managed background workers."""
    validate_runtime_security()
    freeze_agent_bundle()
    await prepare_database()
    app.state.worker_manager = worker_manager
    if worker_manager is not None:
        await worker_manager.start()


@app.on_event("shutdown")
async def shutdown():
    """Stop workers before closing the resources they use."""
    try:
        if worker_manager is not None:
            await worker_manager.stop()
    finally:
        try:
            await CacheClient.close()
        finally:
            await close_db()


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=settings.api.host,
        port=settings.api.port,
        reload=settings.api.reload,
        workers=settings.api.workers,
        proxy_headers=settings.api.proxy_headers,
        forwarded_allow_ips=settings.api.forwarded_allow_ips,
        root_path=settings.api.root_path,
    )
