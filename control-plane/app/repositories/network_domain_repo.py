"""Persistence for the singleton network-domain desired state."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.network_domain import (
    NetworkDomainActivationORM,
    NetworkDomainConfigORM,
    NetworkDomainDNSMutationORM,
    NetworkDomainState,
)


class NetworkDomainRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, *, for_update: bool = False) -> NetworkDomainConfigORM | None:
        statement = select(NetworkDomainConfigORM).where(NetworkDomainConfigORM.id == 1)
        if for_update:
            statement = statement.with_for_update()
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def save_draft(
        self,
        *,
        domain: str,
        dns_provider: str,
        preflight_json: str,
        checked_at: datetime,
        actor: str,
        expected_revision: int | None,
    ) -> NetworkDomainConfigORM:
        row = await self.get(for_update=True)
        if (row is None and expected_revision is not None) or (
            row is not None and row.revision != expected_revision
        ):
            raise ValueError("network domain draft revision changed")
        now = datetime.utcnow()
        if row is None:
            row = NetworkDomainConfigORM(
                id=1,
                desired_domain=domain,
                dns_provider=dns_provider,
                state=NetworkDomainState.DRAFT.value,
                revision=1,
                last_preflight_json=preflight_json,
                last_preflight_at=checked_at.replace(tzinfo=None),
                created_by=actor,
                updated_by=actor,
                created_at=now,
                updated_at=now,
            )
            self.session.add(row)
        else:
            credential_still_applies = (
                row.desired_domain == domain and row.dns_provider == dns_provider
            )
            row.desired_domain = domain
            row.dns_provider = dns_provider
            row.state = NetworkDomainState.DRAFT.value
            row.revision += 1
            row.last_preflight_json = preflight_json
            row.last_preflight_at = checked_at.replace(tzinfo=None)
            row.updated_by = actor
            row.updated_at = now
            if not credential_still_applies:
                row.dns_credential_ciphertext = None
                row.dns_credential_digest = None
                row.dns_credential_hint = None
                row.dns_credential_zone = None
                row.credential_saved_at = None
                row.credential_saved_by = None
        await self.session.flush()
        return row

    async def save_credential(
        self,
        *,
        expected_domain: str,
        expected_revision: int,
        ciphertext: str,
        digest: str,
        hint: str,
        zone: str,
        actor: str,
    ) -> NetworkDomainConfigORM | None:
        row = await self.get(for_update=True)
        if (
            row is None
            or row.desired_domain != expected_domain
            or row.revision != expected_revision
            or row.dns_provider != "cloudflare"
        ):
            return None
        now = datetime.utcnow()
        row.dns_credential_ciphertext = ciphertext
        row.dns_credential_digest = digest
        row.dns_credential_hint = hint
        row.dns_credential_zone = zone
        row.credential_saved_at = now
        row.credential_saved_by = actor
        row.revision += 1
        row.updated_by = actor
        row.updated_at = now
        await self.session.flush()
        return row

    async def dns_mutation_by_idempotency(
        self, key: str
    ) -> NetworkDomainDNSMutationORM | None:
        return (
            await self.session.execute(
                select(NetworkDomainDNSMutationORM).where(
                    NetworkDomainDNSMutationORM.idempotency_key == key
                )
            )
        ).scalar_one_or_none()

    async def active_dns_mutation(self) -> NetworkDomainDNSMutationORM | None:
        return (
            await self.session.execute(
                select(NetworkDomainDNSMutationORM)
                .where(
                    NetworkDomainDNSMutationORM.state.in_(
                        ("pending", "provider_applied", "reconciliation_required")
                    )
                )
                .order_by(NetworkDomainDNSMutationORM.created_at)
                .limit(1)
            )
        ).scalar_one_or_none()

    async def dns_mutation(
        self,
        mutation_id: str,
        *,
        for_update: bool = False,
    ) -> NetworkDomainDNSMutationORM | None:
        statement = select(NetworkDomainDNSMutationORM).where(
            NetworkDomainDNSMutationORM.mutation_id == mutation_id
        )
        if for_update:
            statement = statement.with_for_update()
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def reconcilable_dns_mutations(
        self, limit: int = 10
    ) -> list[NetworkDomainDNSMutationORM]:
        return list(
            (
                await self.session.execute(
                    select(NetworkDomainDNSMutationORM)
                    .where(
                        NetworkDomainDNSMutationORM.state.in_(
                            ("pending", "provider_applied", "reconciliation_required")
                        )
                    )
                    .order_by(NetworkDomainDNSMutationORM.updated_at)
                    .limit(limit)
                )
            ).scalars()
        )

    async def dns_mutations(self, limit: int = 20) -> list[NetworkDomainDNSMutationORM]:
        return list(
            (
                await self.session.execute(
                    select(NetworkDomainDNSMutationORM)
                    .order_by(NetworkDomainDNSMutationORM.created_at.desc())
                    .limit(limit)
                )
            ).scalars()
        )

    async def activation_by_idempotency(
        self, key: str
    ) -> NetworkDomainActivationORM | None:
        return (
            await self.session.execute(
                select(NetworkDomainActivationORM).where(
                    NetworkDomainActivationORM.idempotency_key == key
                )
            )
        ).scalar_one_or_none()

    async def activation(
        self,
        activation_id: str,
        *,
        for_update: bool = False,
    ) -> NetworkDomainActivationORM | None:
        statement = select(NetworkDomainActivationORM).where(
            NetworkDomainActivationORM.activation_id == activation_id
        )
        if for_update:
            statement = statement.with_for_update()
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def active_activation(self) -> NetworkDomainActivationORM | None:
        return (
            await self.session.execute(
                select(NetworkDomainActivationORM)
                .where(NetworkDomainActivationORM.state != "completed")
                .order_by(NetworkDomainActivationORM.created_at)
                .limit(1)
            )
        ).scalar_one_or_none()

    async def latest_activation(self) -> NetworkDomainActivationORM | None:
        return (
            await self.session.execute(
                select(NetworkDomainActivationORM)
                .order_by(NetworkDomainActivationORM.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def activations(self, limit: int = 20) -> list[NetworkDomainActivationORM]:
        return list(
            (
                await self.session.execute(
                    select(NetworkDomainActivationORM)
                    .order_by(NetworkDomainActivationORM.created_at.desc())
                    .limit(limit)
                )
            ).scalars()
        )

    async def set_activation_state(
        self,
        *,
        domain: str,
        config_revision: int,
        state: str,
        actor: str,
    ) -> bool:
        row = await self.get(for_update=True)
        if (
            row is None
            or row.desired_domain != domain
            or row.revision != config_revision
        ):
            return False
        now = datetime.utcnow()
        row.state = state
        row.updated_by = actor
        row.updated_at = now
        await self.session.flush()
        return True

    def add(self, row: object) -> None:
        self.session.add(row)

    async def commit(self) -> None:
        from app.core.db import commit_with_mutation_audit

        await commit_with_mutation_audit(self.session)
