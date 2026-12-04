"""Idempotent external Agent intent and independent approval workflow."""
from __future__ import annotations

import json
import secrets
from datetime import datetime
from typing import Any, Awaitable, Callable
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from app.models.agent_operation import (
    AgentIntentCreate,
    AgentIntentKind,
    AgentOperationORM,
    AgentOperationResponse,
    AgentOperationState,
)
from app.models.network import NetworkPolicyCreate, RouteState
from app.core.agent_api_config import agent_api_settings
from app.repositories.agent_operation_repo import AgentOperationRepository
from app.services.network_service import NetworkService


class AgentOperationNotFound(LookupError):
    pass


class AgentOperationConflict(ValueError):
    pass


class AgentOperationBudgetExceeded(ValueError):
    pass


class AgentOperationService:
    def __init__(
        self,
        repository: AgentOperationRepository,
        network_service: NetworkService | None = None,
        route_publisher: Callable[[str, str, str, bool], Awaitable[Any]] | None = None,
    ) -> None:
        self.repository = repository
        self.network_service = network_service
        self.route_publisher = route_publisher

    async def propose(
        self,
        agent_id: str,
        payload: AgentIntentCreate,
        *,
        consume_budget: bool = True,
    ) -> AgentOperationResponse:
        existing = await self.repository.by_idempotency(agent_id, payload.idempotency_key)
        parameters = self._validate_parameters(payload)
        if existing:
            if not self._same_request(existing, payload, parameters):
                raise AgentOperationConflict(
                    "Idempotency key was already used for a different Agent intent"
                )
            return self.response(existing)
        risk = {
            AgentIntentKind.DIAGNOSIS: "low",
            AgentIntentKind.POLICY_PROPOSE: "medium",
            AgentIntentKind.ROUTE_CHANGE: "high",
        }[payload.kind]
        if payload.kind in {AgentIntentKind.POLICY_PROPOSE, AgentIntentKind.ROUTE_CHANGE} and not payload.target_id:
            raise AgentOperationConflict("target_id is required for this intent kind")
        operation = AgentOperationORM(
            operation_id=f"aop_{uuid4().hex}",
            agent_id=agent_id,
            kind=payload.kind.value,
            risk=risk,
            target_id=payload.target_id,
            parameters_json=json.dumps(parameters, separators=(",", ":"), sort_keys=True),
            reason=payload.reason,
            idempotency_key=payload.idempotency_key,
        )
        try:
            async with self.repository.session.begin_nested():
                if consume_budget:
                    now = datetime.utcnow()
                    window_start = now.replace(minute=0, second=0, microsecond=0)
                    if not await self.repository.consume_intent_budget(
                        agent_id,
                        window_start,
                        limit=agent_api_settings.intents_per_hour,
                        now=now,
                    ):
                        raise AgentOperationBudgetExceeded(
                            "Agent hourly intent budget exceeded"
                        )
                self.repository.add(operation)
                await self.repository.flush()
        except IntegrityError:
            existing = await self.repository.by_idempotency(agent_id, payload.idempotency_key)
            if existing and self._same_request(existing, payload, parameters):
                return self.response(existing)
            raise AgentOperationConflict(
                "Idempotency key was concurrently used for a different Agent intent"
            ) from None
        return self.response(operation)

    @staticmethod
    def _same_request(
        operation: AgentOperationORM,
        payload: AgentIntentCreate,
        parameters: dict,
    ) -> bool:
        return (
            operation.kind == payload.kind.value
            and operation.target_id == payload.target_id
            and operation.reason == payload.reason
            and json.loads(operation.parameters_json) == parameters
        )

    @staticmethod
    def _validate_parameters(payload: AgentIntentCreate) -> dict:
        if payload.kind == AgentIntentKind.DIAGNOSIS:
            allowed = {"surfaces", "node_ids"}
            if set(payload.parameters) - allowed:
                raise AgentOperationConflict("Diagnosis intent contains unsupported parameters")
            surfaces = payload.parameters.get("surfaces", [])
            node_ids = payload.parameters.get("node_ids", [])
            valid_surfaces = {
                "nodes",
                "overlay",
                "links",
                "routes",
                "relays",
                "services",
                "transfers",
            }
            if (
                not isinstance(surfaces, list)
                or len(surfaces) > 16
                or any(not isinstance(value, str) or value not in valid_surfaces for value in surfaces)
                or not isinstance(node_ids, list)
                or len(node_ids) > 128
                or any(
                    not isinstance(value, str)
                    or not value
                    or len(value) > 64
                    for value in node_ids
                )
            ):
                raise AgentOperationConflict("Diagnosis intent has invalid bounded selectors")
            return {
                "surfaces": list(dict.fromkeys(surfaces)),
                "node_ids": list(dict.fromkeys(node_ids)),
            }
        if payload.kind == AgentIntentKind.POLICY_PROPOSE:
            try:
                policy = NetworkPolicyCreate.model_validate(payload.parameters)
            except ValidationError:
                raise AgentOperationConflict("Policy proposal failed schema validation") from None
            if payload.target_id != policy.name:
                raise AgentOperationConflict("Policy proposal target_id must match the policy name")
            return policy.model_dump(mode="json", exclude_none=True)
        if payload.kind == AgentIntentKind.ROUTE_CHANGE:
            if set(payload.parameters) != {"state"}:
                raise AgentOperationConflict("Route change requires only the state parameter")
            try:
                state = RouteState(payload.parameters["state"])
            except (TypeError, ValueError):
                raise AgentOperationConflict("Route change state is invalid") from None
            return {"state": state.value}
        raise AgentOperationConflict("Unsupported Agent intent kind")

    async def get(self, operation_id: str, *, agent_id: str | None = None) -> AgentOperationResponse:
        operation = await self.repository.by_id(operation_id)
        if operation is None or (agent_id is not None and operation.agent_id != agent_id):
            raise AgentOperationNotFound("Agent operation not found")
        return self.response(operation)

    async def list(
        self, *, state: AgentOperationState | None = None, limit: int = 100
    ) -> list[AgentOperationResponse]:
        return [
            self.response(item)
            for item in await self.repository.list(state=state.value if state else None, limit=limit)
        ]

    async def approve(self, operation_id: str, *, actor: str) -> AgentOperationResponse:
        operation = await self.repository.by_id(operation_id)
        if operation is None:
            raise AgentOperationNotFound("Agent operation not found")
        if operation.state != AgentOperationState.PENDING.value:
            raise AgentOperationConflict("Only pending Agent operations can be approved")
        if secrets.compare_digest(operation.agent_id, actor):
            raise AgentOperationConflict("Agent operation requester cannot approve its own intent")
        approved_at = datetime.utcnow()
        if not await self.repository.claim_pending(
            operation_id,
            state=AgentOperationState.APPROVED.value,
            actor=actor,
            approved_at=approved_at,
        ):
            raise AgentOperationConflict("Only pending Agent operations can be approved")
        operation = await self.repository.by_id(operation_id)
        assert operation is not None
        try:
            if operation.kind == AgentIntentKind.ROUTE_CHANGE.value:
                # Route mutations commit durable outbox checkpoints around the
                # provider call and therefore cannot run inside a savepoint.
                result = await self._execute(operation, actor=actor)
            else:
                async with self.repository.session.begin_nested():
                    result = await self._execute(operation, actor=actor)
        except Exception as exc:
            operation.state = AgentOperationState.FAILED.value
            operation.error_code = type(exc).__name__[:64]
            operation.result_json = "{}"
            operation.completed_at = datetime.utcnow()
            await self.repository.flush()
            return self.response(operation)
        operation.state = AgentOperationState.COMPLETED.value
        operation.result_json = json.dumps(result, separators=(",", ":"), sort_keys=True)
        operation.completed_at = datetime.utcnow()
        await self.repository.flush()
        return self.response(operation)

    async def cancel(self, operation_id: str, *, actor: str) -> AgentOperationResponse:
        operation = await self.repository.by_id(operation_id)
        if operation is None:
            raise AgentOperationNotFound("Agent operation not found")
        if operation.state != AgentOperationState.PENDING.value:
            raise AgentOperationConflict("Only pending Agent operations can be cancelled")
        if not await self.repository.claim_pending(
            operation_id,
            state=AgentOperationState.CANCELLED.value,
            actor=actor,
            completed_at=datetime.utcnow(),
        ):
            raise AgentOperationConflict("Only pending Agent operations can be cancelled")
        operation = await self.repository.by_id(operation_id)
        assert operation is not None
        return self.response(operation)

    async def _execute(self, operation: AgentOperationORM, *, actor: str) -> dict:
        if operation.kind == AgentIntentKind.DIAGNOSIS.value:
            return {"status": "diagnosis_approved"}
        if self.network_service is None:
            raise AgentOperationConflict("Network operation executor is unavailable")
        parameters = json.loads(operation.parameters_json)
        if operation.kind == AgentIntentKind.POLICY_PROPOSE.value:
            policy = await self.network_service.create_policy_candidate(
                NetworkPolicyCreate.model_validate(parameters), actor=actor
            )
            return {"policy_id": policy.policy_id, "revision": policy.revision}
        if operation.kind == AgentIntentKind.ROUTE_CHANGE.value:
            state = RouteState(parameters.get("state"))
            route = await self.network_service.set_route_state(
                operation.target_id or "",
                state,
                actor=actor,
                publisher=self.route_publisher,
                idempotency_key=f"agent-op:{operation.operation_id}",
            )
            return {"route_id": route.route_id, "state": route.state.value}
        raise AgentOperationConflict("Unsupported Agent intent kind")

    @staticmethod
    def response(operation: AgentOperationORM) -> AgentOperationResponse:
        return AgentOperationResponse(
            operation_id=operation.operation_id,
            agent_id=operation.agent_id,
            kind=operation.kind,
            risk=operation.risk,
            target_id=operation.target_id,
            parameters=json.loads(operation.parameters_json),
            reason=operation.reason,
            idempotency_key=operation.idempotency_key,
            state=operation.state,
            requested_at=operation.requested_at,
            approved_by=operation.approved_by,
            approved_at=operation.approved_at,
            completed_at=operation.completed_at,
            result=json.loads(operation.result_json),
            error_code=operation.error_code,
        )
