"""Smoke check for storage backend integration config."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.api.routes.files import get_storage_backend as route_get_storage_backend
from app.core.db import async_session_factory, engine, init_db
from app.repositories.file_repo import FileManifestRepository, ProviderInventoryRepository, ProviderReputationRepository
from app.repositories.node_repo import NodeRepository
from app.services.file_service import FileService


async def main() -> None:
    await init_db()
    async with async_session_factory() as session:
        service = FileService(
            FileManifestRepository(session),
            ProviderInventoryRepository(session),
            NodeRepository(session),
            ProviderReputationRepository(session),
        )
        backend = service.storage_backend()
        assert backend.backend
        assert backend.mode in {"unassigned", "assigned-device", "s3-compatible"}
        assert "garage" in backend.preferred_backends
        route_backend = await route_get_storage_backend(True, service)
        assert route_backend.backend == backend.backend
        print("storage_backend_ok")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
