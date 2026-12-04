"""Database smoke check for encrypted storage connector persistence."""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

from cryptography.fernet import Fernet
from sqlalchemy import delete

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.db import async_session_factory, engine, init_db
from app.core.storage_credentials import StorageCredentialCipher
from app.models.storage_connector import (
    StorageConnectorCreate,
    StorageConnectorCredentials,
    StorageConnectorKind,
    StorageConnectorORM,
    StorageConnectorUpdate,
)
from app.repositories.node_repo import NodeRepository
from app.repositories.storage_connector_repo import StorageConnectorRepository
from app.services.storage_connector_service import StorageConnectorService


async def main() -> None:
    await init_db()
    suffix = uuid.uuid4().hex[:8]
    name = f"Storage connector smoke {suffix}"
    connector_id = None
    secret = f"smoke-secret-{suffix}"

    async with async_session_factory() as session:
        repo = StorageConnectorRepository(session)
        cipher = StorageCredentialCipher(Fernet.generate_key().decode("ascii"))
        service = StorageConnectorService(repo, NodeRepository(session), cipher=cipher)
        try:
            connector = await service.create_connector(
                StorageConnectorCreate(
                    name=name,
                    kind=StorageConnectorKind.WEBDAV,
                    endpoint_url="https://nas.invalid/dav",
                    base_path="backup",
                    egress_allow_cidrs=["10.4.5.6/8", "10.0.0.0/8"],
                    egress_allow_hostnames=["NAS.INTERNAL.", "nas.internal"],
                    credentials=StorageConnectorCredentials(
                        username="smoke",
                        password=secret,
                    ),
                    metadata={"suite": "database-smoke"},
                )
            )
            connector_id = connector.connector_id
            assert connector.has_credentials is True
            assert connector.egress_allow_cidrs == ["10.0.0.0/8"]
            assert connector.egress_allow_hostnames == ["nas.internal"]
            assert "credentials" not in connector.model_dump()

            stored = await repo.get_by_connector_id(connector_id)
            assert stored is not None
            assert secret not in stored.credentials_encrypted
            assert stored.egress_allow_cidrs_json == '["10.0.0.0/8"]'
            assert stored.egress_allow_hostnames_json == '["nas.internal"]'
            assert cipher.decrypt(stored.credentials_encrypted).password.get_secret_value() == secret

            updated = await service.update_connector(
                connector_id,
                StorageConnectorUpdate(
                    name=f"{name} updated",
                    verify_tls=False,
                    egress_allow_cidrs=["192.168.4.9/24"],
                    egress_allow_hostnames=["backup.internal"],
                ),
            )
            assert updated is not None
            assert updated.verify_tls is False
            assert updated.egress_allow_cidrs == ["192.168.4.0/24"]
            assert updated.egress_allow_hostnames == ["backup.internal"]
            assert updated.has_credentials is True
            assert len(await service.list_connectors(kind=StorageConnectorKind.WEBDAV)) >= 1
            print("storage_connectors_ok")
        finally:
            if connector_id is not None:
                await session.execute(
                    delete(StorageConnectorORM).where(
                        StorageConnectorORM.connector_id == connector_id
                    )
                )
            await session.commit()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
