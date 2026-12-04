"""Real API and static UI entrypoint for the isolated browser gate."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

if os.environ.get("VPSAGG_BROWSER_E2E") != "1":
    raise RuntimeError("this entrypoint is only for the isolated browser gate")
if os.environ.get("VPSAGG_DISABLE_ENV_FILES") != "1":
    raise RuntimeError("deployment environment files must be disabled")
if not os.environ.get("CP_DB_URL", "").startswith("sqlite+aiosqlite:///"):
    raise RuntimeError("browser gate requires its disposable SQLite database")

from app.api import create_app
from app.core.db import close_db, prepare_database


@asynccontextmanager
async def lifespan(_app):
    await prepare_database()
    try:
        yield
    finally:
        await close_db()


class SPAStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        try:
            return await super().get_response(path, scope)
        except HTTPException as error:
            if error.status_code != 404 or path.startswith(("api/", "assets/")):
                raise
            return await super().get_response("index.html", scope)


app = create_app()
app.router.lifespan_context = lifespan
frontend_dist = Path(__file__).resolve().parents[4] / "frontend" / "dist"
app.mount("/", SPAStaticFiles(directory=frontend_dist, html=True))
