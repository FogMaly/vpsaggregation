#!/usr/bin/env python3
"""
Entrypoint for VPS Aggregation Control Plane.
"""
from __future__ import annotations

import uvicorn

from app.api import create_app
from app.core.config import settings
from app.core.db import init_db, close_db

app = create_app()


@app.on_event("startup")
async def startup():
    """Initialize database connection pool on startup."""
    await init_db()


@app.on_event("shutdown")
async def shutdown():
    """Close database connections on shutdown."""
    await close_db()


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=settings.api.host,
        port=settings.api.port,
        reload=settings.api.reload,
        workers=settings.api.workers,
    )
