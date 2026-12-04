"""
Transfer scheduling strategy version service.
"""
from __future__ import annotations

import json
import uuid

from app.models.strategy import (
    TransferStrategyAuditResponse,
    TransferStrategyCreate,
    TransferStrategyListResponse,
    TransferStrategyORM,
    TransferStrategyResponse,
    TransferStrategyWeights,
)
from app.repositories.strategy_repo import TransferStrategyAuditRepository, TransferStrategyRepository


class StrategyService:
    def __init__(self, strategy_repo: TransferStrategyRepository, audit_repo: TransferStrategyAuditRepository | None = None):
        self.strategy_repo = strategy_repo
        self.audit_repo = audit_repo or TransferStrategyAuditRepository(strategy_repo.session)

    async def create_strategy(
        self,
        payload: TransferStrategyCreate,
        *,
        actor: str,
    ) -> TransferStrategyResponse:
        weights = payload.weights
        previous_active = await self.strategy_repo.get_active()
        strategy = await self.strategy_repo.create(
            strategy_id=f"strat_{uuid.uuid4().hex[:16]}",
            name=payload.name,
            version=await self.strategy_repo.next_version(),
            is_active=False,
            weight_health=weights.health,
            weight_bandwidth=weights.bandwidth,
            weight_latency=weights.latency,
            weight_load=weights.load,
            weight_reputation=weights.reputation,
            weight_priority=weights.priority,
            source_json=payload.source_json or json.dumps({"weights": weights.model_dump()}, ensure_ascii=False),
            notes=payload.notes,
            created_by=actor,
        )
        await self._record_audit(
            action="create",
            strategy_id=strategy.strategy_id,
            previous_strategy_id=previous_active.strategy_id if previous_active else None,
            actor=actor,
            detail={"name": payload.name, "activate": payload.activate, "weights": weights.model_dump()},
        )
        if payload.activate:
            strategy = await self.strategy_repo.activate(strategy.strategy_id) or strategy
            await self._record_audit(
                action="activate",
                strategy_id=strategy.strategy_id,
                previous_strategy_id=previous_active.strategy_id if previous_active else None,
                actor=actor,
                detail={"via": "create_strategy", "weights": weights.model_dump()},
            )
        return self._response(strategy)

    async def list_strategies(self, limit: int = 50) -> TransferStrategyListResponse:
        strategies = await self.strategy_repo.list_recent(limit=limit)
        active = next((item for item in strategies if item.is_active), None) or await self.strategy_repo.get_active()
        audits = await self.audit_repo.list_recent(limit=limit)
        latest_state_change = await self.audit_repo.get_latest_state_change()
        rollback_strategy_id = self._rollback_strategy_id(
            active.strategy_id if active else None,
            [latest_state_change] if latest_state_change else [],
        )
        return TransferStrategyListResponse(
            active_strategy_id=active.strategy_id if active else None,
            rollback_strategy_id=rollback_strategy_id,
            strategies=[self._response(item) for item in strategies],
            audits=[TransferStrategyAuditResponse.model_validate(item) for item in audits],
        )

    async def get_strategy(self, strategy_id: str) -> TransferStrategyResponse | None:
        strategy = await self.strategy_repo.get_by_strategy_id(strategy_id)
        return self._response(strategy) if strategy else None

    async def activate_strategy(self, strategy_id: str, actor: str = "operator") -> TransferStrategyResponse | None:
        previous_active = await self.strategy_repo.get_active()
        strategy = await self.strategy_repo.activate(strategy_id)
        if strategy:
            await self._record_audit(
                action="activate",
                strategy_id=strategy.strategy_id,
                previous_strategy_id=previous_active.strategy_id if previous_active else None,
                actor=actor,
                detail={"via": "activate_strategy"},
            )
        return self._response(strategy) if strategy else None

    async def rollback_active_strategy(self, actor: str = "operator") -> TransferStrategyResponse | None:
        active = await self.strategy_repo.get_active()
        latest_activation = await self.audit_repo.get_latest_state_change()
        rollback_strategy_id = self._rollback_strategy_id(
            active.strategy_id if active else None,
            [latest_activation] if latest_activation else [],
        )
        if not rollback_strategy_id:
            return None
        strategy = await self.strategy_repo.activate(rollback_strategy_id)
        if strategy:
            await self._record_audit(
                action="rollback",
                strategy_id=strategy.strategy_id,
                previous_strategy_id=active.strategy_id if active else None,
                actor=actor,
                detail={"via": "rollback_active_strategy"},
            )
        return self._response(strategy) if strategy else None

    async def active_weights(self) -> TransferStrategyWeights | None:
        strategy = await self.strategy_repo.get_active()
        return self._weights(strategy) if strategy else None

    def _rollback_strategy_id(self, active_strategy_id: str | None, audits: list) -> str | None:
        for audit in audits:
            if (
                audit
                and audit.action in {"activate", "rollback"}
                and audit.strategy_id == active_strategy_id
                and audit.previous_strategy_id
                and audit.previous_strategy_id != active_strategy_id
            ):
                return audit.previous_strategy_id
        return None

    async def _record_audit(
        self,
        action: str,
        strategy_id: str | None,
        previous_strategy_id: str | None,
        actor: str,
        detail: dict,
    ) -> None:
        await self.audit_repo.create(
            audit_id=f"audit_{uuid.uuid4().hex[:16]}",
            action=action,
            strategy_id=strategy_id,
            previous_strategy_id=previous_strategy_id,
            actor=actor or "operator",
            detail_json=json.dumps(detail, ensure_ascii=False),
        )

    def _response(self, strategy: TransferStrategyORM) -> TransferStrategyResponse:
        return TransferStrategyResponse(
            id=strategy.id,
            strategy_id=strategy.strategy_id,
            name=strategy.name,
            version=strategy.version,
            is_active=strategy.is_active,
            weights=self._weights(strategy),
            source_json=strategy.source_json,
            notes=strategy.notes,
            created_by=strategy.created_by,
            created_at=strategy.created_at,
            activated_at=strategy.activated_at,
        )

    def _weights(self, strategy: TransferStrategyORM) -> TransferStrategyWeights:
        return TransferStrategyWeights(
            health=strategy.weight_health,
            bandwidth=strategy.weight_bandwidth,
            latency=strategy.weight_latency,
            load=strategy.weight_load,
            reputation=strategy.weight_reputation,
            priority=strategy.weight_priority,
        )
