"""
Repositories for file manifests and provider inventory.
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.file import FileManifestORM, ProviderInventoryORM, ProviderReputationORM
from app.repositories.base import BaseRepository


class FileManifestRepository(BaseRepository[FileManifestORM]):
    def __init__(self, session: AsyncSession):
        super().__init__(FileManifestORM, session)

    async def get_by_content_hash(self, content_hash: str) -> Optional[FileManifestORM]:
        return await self.get_by(content_hash=content_hash)

    async def get_file_names_by_hashes(self, content_hashes: set[str]) -> dict[str, str]:
        hashes = tuple(h for h in content_hashes if h)
        if not hashes:
            return {}
        stmt = select(self.model.content_hash, self.model.file_name).where(
            self.model.content_hash.in_(hashes)
        )
        result = await self.session.execute(stmt)
        return {
            content_hash: file_name
            for content_hash, file_name in result.all()
            if file_name
        }

    async def get_by_content_hash_for_update(
        self,
        content_hash: str,
    ) -> Optional[FileManifestORM]:
        result = await self.session.execute(
            select(self.model)
            .where(self.model.content_hash == content_hash)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def upsert_manifest(self, values: dict) -> FileManifestORM:
        existing = await self.get_by_content_hash(values["content_hash"])
        if existing:
            stmt = (
                update(self.model)
                .where(self.model.content_hash == values["content_hash"])
                .values(**values, updated_at=datetime.utcnow())
                .returning(self.model)
            )
            result = await self.session.execute(stmt)
            await self.session.flush()
            return result.scalar_one()
        return await self.create(**values)

    async def search_manifests(
        self,
        query: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[FileManifestORM]:
        stmt = select(self.model)
        if query:
            pattern = f"%{query.strip()}%"
            stmt = stmt.where(
                or_(
                    self.model.file_name.ilike(pattern),
                    self.model.content_hash.ilike(pattern),
                    self.model.metadata_json.ilike(pattern),
                )
            )
        stmt = stmt.order_by(self.model.updated_at.desc()).offset(offset).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())


class ProviderInventoryRepository(BaseRepository[ProviderInventoryORM]):
    def __init__(self, session: AsyncSession):
        super().__init__(ProviderInventoryORM, session)

    async def get_by_inventory_id(self, inventory_id: str) -> Optional[ProviderInventoryORM]:
        return await self.get_by(inventory_id=inventory_id)

    async def get_by_inventory_id_for_update(
        self,
        inventory_id: str,
    ) -> Optional[ProviderInventoryORM]:
        result = await self.session.execute(
            select(self.model)
            .where(self.model.inventory_id == inventory_id)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def get_for_provider_content(self, provider_id: str, content_hash: str) -> Optional[ProviderInventoryORM]:
        return await self.get_by(provider_id=provider_id, content_hash=content_hash)

    async def list_for_provider(self, provider_id: str, limit: int = 100) -> List[ProviderInventoryORM]:
        stmt = (
            select(self.model)
            .where(self.model.provider_id == provider_id)
            .order_by(self.model.updated_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_for_content(self, content_hash: str, limit: int = 100) -> List[ProviderInventoryORM]:
        stmt = (
            select(self.model)
            .where(self.model.content_hash == content_hash)
            .order_by(self.model.updated_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_for_contents(
        self, content_hashes: set[str]
    ) -> dict[str, List[ProviderInventoryORM]]:
        hashes = tuple(h for h in content_hashes if h)
        if not hashes:
            return {}
        stmt = (
            select(self.model)
            .where(self.model.content_hash.in_(hashes))
            .order_by(self.model.updated_at.desc())
        )
        result = await self.session.execute(stmt)
        grouped: dict[str, List[ProviderInventoryORM]] = {}
        for item in result.scalars().all():
            grouped.setdefault(item.content_hash, []).append(item)
        return grouped

    async def list_available_for_content(self, content_hash: str, limit: int = 100) -> List[ProviderInventoryORM]:
        now = datetime.utcnow()
        stmt = (
            select(self.model)
            .where(
                self.model.content_hash == content_hash,
                self.model.status == "available",
                or_(self.model.expires_at.is_(None), self.model.expires_at > now),
            )
            .order_by(self.model.current_load.asc(), self.model.updated_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def count_by_provider(self, provider_id: str, available_only: bool = False) -> int:
        now = datetime.utcnow()
        stmt = select(func.count()).select_from(self.model).where(self.model.provider_id == provider_id)
        if available_only:
            stmt = stmt.where(
                self.model.status == "available",
                or_(self.model.expires_at.is_(None), self.model.expires_at > now),
            )
        result = await self.session.execute(stmt)
        return int(result.scalar_one())

    async def list_provider_ids(self, limit: int = 500, offset: int = 0) -> List[str]:
        stmt = (
            select(self.model.provider_id)
            .distinct()
            .order_by(self.model.provider_id.asc())
            .offset(offset)
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return [provider_id for provider_id in result.scalars().all() if provider_id]

    async def upsert_inventory(self, values: dict) -> ProviderInventoryORM:
        existing = await self.get_for_provider_content(values["provider_id"], values["content_hash"])
        if existing:
            protected_fields = {
                "id",
                "inventory_id",
                "provider_id",
                "content_hash",
                "failure_count",
                "success_count",
                "reputation_score",
                "last_failure_at",
                "last_success_at",
                "cooldown_until",
            }
            update_values = {key: value for key, value in values.items() if key not in protected_fields}
            stmt = (
                update(self.model)
                .where(
                    and_(
                        self.model.provider_id == values["provider_id"],
                        self.model.content_hash == values["content_hash"],
                    )
                )
                .values(**update_values, updated_at=datetime.utcnow())
                .returning(self.model)
            )
            result = await self.session.execute(stmt)
            await self.session.flush()
            return result.scalar_one()
        return await self.create(**values)

    async def update_by_inventory_id(self, inventory_id: str, values: dict) -> Optional[ProviderInventoryORM]:
        stmt = (
            update(self.model)
            .where(self.model.inventory_id == inventory_id)
            .values(**values, updated_at=datetime.utcnow())
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()

    async def mark_failure(self, provider_id: str, content_hash: str, cooldown_until: datetime) -> Optional[ProviderInventoryORM]:
        existing = await self.get_for_provider_content(provider_id, content_hash)
        if not existing:
            return None
        stmt = (
            update(self.model)
            .where(
                and_(
                    self.model.provider_id == provider_id,
                    self.model.content_hash == content_hash,
                )
            )
            .values(
                failure_count=(existing.failure_count or 0) + 1,
                reputation_score=max(
                    0.0,
                    (existing.reputation_score if existing.reputation_score is not None else settings.transfer.provider_reputation_initial_score)
                    - settings.transfer.provider_reputation_failure_penalty,
                ),
                last_failure_at=datetime.utcnow(),
                cooldown_until=cooldown_until,
                updated_at=datetime.utcnow(),
            )
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()

    async def mark_success(self, provider_id: str, content_hash: str) -> Optional[ProviderInventoryORM]:
        existing = await self.get_for_provider_content(provider_id, content_hash)
        if not existing:
            return None
        next_failure_count = max((existing.failure_count or 0) - 1, 0)
        next_reputation_score = min(
            1.0,
            (existing.reputation_score if existing.reputation_score is not None else settings.transfer.provider_reputation_initial_score)
            + settings.transfer.provider_reputation_success_boost,
        )
        stmt = (
            update(self.model)
            .where(
                and_(
                    self.model.provider_id == provider_id,
                    self.model.content_hash == content_hash,
                )
            )
            .values(
                failure_count=next_failure_count,
                success_count=(existing.success_count or 0) + 1,
                reputation_score=next_reputation_score,
                last_success_at=datetime.utcnow(),
                cooldown_until=None,
                updated_at=datetime.utcnow(),
            )
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one_or_none()

class ProviderReputationRepository(BaseRepository[ProviderReputationORM]):
    def __init__(self, session: AsyncSession):
        super().__init__(ProviderReputationORM, session)

    async def get_by_provider_id(self, provider_id: str) -> Optional[ProviderReputationORM]:
        return await self.get_by(provider_id=provider_id)

    async def get_many(self, provider_ids: set[str]) -> dict[str, ProviderReputationORM]:
        if not provider_ids:
            return {}
        stmt = select(self.model).where(self.model.provider_id.in_(provider_ids))
        result = await self.session.execute(stmt)
        return {item.provider_id: item for item in result.scalars().all()}

    async def list_profiles(self, limit: int = 100, offset: int = 0) -> List[ProviderReputationORM]:
        stmt = self._ordered_query().offset(offset).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    def _ordered_query(self):
        return select(self.model).order_by(self.model.reputation_score.desc(), self.model.updated_at.desc())

    async def ensure_provider(self, provider_id: str) -> ProviderReputationORM:
        existing = await self.get_by_provider_id(provider_id)
        if existing:
            return existing
        return await self.create(
            provider_id=provider_id,
            reputation_score=settings.transfer.provider_reputation_initial_score,
        )

    async def mark_failure(self, provider_id: str) -> ProviderReputationORM:
        existing = await self.ensure_provider(provider_id)
        next_reputation_score = max(
            0.0,
            (existing.reputation_score if existing.reputation_score is not None else settings.transfer.provider_reputation_initial_score)
            - settings.transfer.provider_reputation_failure_penalty,
        )
        stmt = (
            update(self.model)
            .where(self.model.provider_id == provider_id)
            .values(
                failure_count=(existing.failure_count or 0) + 1,
                reputation_score=next_reputation_score,
                last_failure_at=datetime.utcnow(),
                updated_at=datetime.utcnow(),
            )
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one()

    async def mark_success(self, provider_id: str) -> ProviderReputationORM:
        existing = await self.ensure_provider(provider_id)
        next_reputation_score = min(
            1.0,
            (existing.reputation_score if existing.reputation_score is not None else settings.transfer.provider_reputation_initial_score)
            + settings.transfer.provider_reputation_success_boost,
        )
        stmt = (
            update(self.model)
            .where(self.model.provider_id == provider_id)
            .values(
                success_count=(existing.success_count or 0) + 1,
                reputation_score=next_reputation_score,
                last_success_at=datetime.utcnow(),
                updated_at=datetime.utcnow(),
            )
            .returning(self.model)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one()
