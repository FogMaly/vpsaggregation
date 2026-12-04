"""CRUD, encryption, and health state for storage connectors."""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime
from typing import Any, Optional

from app.core.storage_credentials import (
    StorageCredentialCipher,
    StorageCredentialDecryptionError,
    StorageCredentialKeyUnavailableError,
)
from app.models.storage_connector import (
    StorageConnectorCreate,
    StorageConnectorKind,
    StorageConnectorORM,
    StorageConnectorResponse,
    StorageConnectorStatus,
    StorageConnectorTestResponse,
    StorageConnectorUpdate,
)
from app.repositories.node_repo import NodeRepository
from app.repositories.storage_connector_repo import StorageConnectorRepository
from app.services.storage_connector_probe import (
    StorageConnectorProbe,
    StorageConnectorProbeError,
)


class StorageConnectorNotFoundError(LookupError):
    pass


class StorageConnectorNodeNotFoundError(LookupError):
    pass


class StorageConnectorConflictError(ValueError):
    pass


class StorageConnectorService:
    PROBE_FIELDS = frozenset(
        {
            "kind",
            "endpoint_url",
            "bucket",
            "base_path",
            "region",
            "verify_tls",
            "egress_allow_cidrs",
            "egress_allow_hostnames",
            "credentials",
        }
    )

    def __init__(
        self,
        connector_repo: StorageConnectorRepository,
        node_repo: NodeRepository,
        *,
        cipher: StorageCredentialCipher | None = None,
        probe: StorageConnectorProbe | None = None,
    ) -> None:
        self.connector_repo = connector_repo
        self.node_repo = node_repo
        self.cipher = cipher or StorageCredentialCipher()
        self.probe = probe or StorageConnectorProbe()

    async def create_connector(
        self,
        payload: StorageConnectorCreate,
    ) -> StorageConnectorResponse:
        if await self.connector_repo.get_by_name(payload.name):
            raise StorageConnectorConflictError
        if payload.node_id:
            await self._require_node(payload.node_id)

        connector_id = await self._new_connector_id()
        encrypted = self.cipher.encrypt(payload.credentials)
        connector = await self.connector_repo.create(
            connector_id=connector_id,
            name=payload.name,
            kind=payload.kind.value,
            endpoint_url=payload.endpoint_url,
            bucket=payload.bucket,
            base_path=payload.base_path,
            region=payload.region,
            node_id=payload.node_id,
            enabled=payload.enabled,
            verify_tls=payload.verify_tls,
            egress_allow_cidrs_json=_encode_json(payload.egress_allow_cidrs),
            egress_allow_hostnames_json=_encode_json(payload.egress_allow_hostnames),
            status=(
                StorageConnectorStatus.UNKNOWN.value
                if payload.enabled
                else StorageConnectorStatus.DISABLED.value
            ),
            credentials_encrypted=encrypted,
            metadata_json=_encode_json(payload.metadata),
        )
        return self._response(connector)

    async def list_connectors(
        self,
        *,
        kind: Optional[StorageConnectorKind] = None,
        enabled: Optional[bool] = None,
        connector_status: Optional[StorageConnectorStatus] = None,
        node_id: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[StorageConnectorResponse]:
        connectors = await self.connector_repo.list_connectors(
            kind=kind.value if kind else None,
            enabled=enabled,
            status=connector_status.value if connector_status else None,
            node_id=node_id,
            limit=limit,
            offset=offset,
        )
        return [self._response(connector) for connector in connectors]

    async def get_connector(self, connector_id: str) -> Optional[StorageConnectorResponse]:
        connector = await self.connector_repo.get_by_connector_id(connector_id)
        return self._response(connector) if connector else None

    async def update_connector(
        self,
        connector_id: str,
        payload: StorageConnectorUpdate,
    ) -> Optional[StorageConnectorResponse]:
        current = await self.connector_repo.get_by_connector_id(connector_id)
        if current is None:
            return None

        fields = set(payload.model_fields_set)
        values = payload.model_dump(exclude_unset=True, exclude={"credentials"})
        if "name" in fields and payload.name is not None:
            duplicate = await self.connector_repo.get_by_name(payload.name)
            if duplicate is not None and duplicate.connector_id != connector_id:
                raise StorageConnectorConflictError
        if "node_id" in fields and payload.node_id:
            await self._require_node(payload.node_id)
        if "kind" in values and values["kind"] is not None:
            values["kind"] = values["kind"].value
        if "metadata" in values:
            values["metadata_json"] = _encode_json(values.pop("metadata") or {})
        if "egress_allow_cidrs" in values:
            values["egress_allow_cidrs_json"] = _encode_json(
                values.pop("egress_allow_cidrs") or []
            )
        if "egress_allow_hostnames" in values:
            values["egress_allow_hostnames_json"] = _encode_json(
                values.pop("egress_allow_hostnames") or []
            )
        if "credentials" in fields:
            values["credentials_encrypted"] = self.cipher.encrypt(payload.credentials)

        effective_kind = values.get("kind", current.kind)
        effective_bucket = values.get("bucket", current.bucket)
        if effective_kind == StorageConnectorKind.S3.value and not effective_bucket:
            raise ValueError("s3 connector requires bucket")

        effective_enabled = values.get("enabled", current.enabled)
        if not effective_enabled:
            values["status"] = StorageConnectorStatus.DISABLED.value
        elif current.status == StorageConnectorStatus.DISABLED.value or fields.intersection(
            self.PROBE_FIELDS
        ):
            values.update(
                status=StorageConnectorStatus.UNKNOWN.value,
                last_checked_at=None,
                last_error_code=None,
                last_latency_ms=None,
                capacity_total_bytes=None,
                capacity_available_bytes=None,
            )
        if not values:
            return self._response(current)

        updated = await self.connector_repo.update_by_connector_id(connector_id, values)
        return self._response(updated) if updated else None

    async def delete_connector(self, connector_id: str) -> bool:
        return await self.connector_repo.delete_by_connector_id(connector_id)

    async def test_connector(self, connector_id: str) -> StorageConnectorTestResponse:
        connector = await self.connector_repo.get_by_connector_id(connector_id)
        if connector is None:
            raise StorageConnectorNotFoundError

        checked_at = datetime.utcnow()
        started = time.perf_counter()
        if not connector.enabled:
            return await self._record_probe_failure(
                connector,
                checked_at=checked_at,
                latency_ms=0.0,
                error_code="connector_disabled",
                status=StorageConnectorStatus.DISABLED,
            )

        try:
            credentials = self.cipher.decrypt(connector.credentials_encrypted)
        except StorageCredentialKeyUnavailableError:
            return await self._record_probe_failure(
                connector,
                checked_at=checked_at,
                latency_ms=_elapsed_ms(started),
                error_code="credential_key_unavailable",
            )
        except StorageCredentialDecryptionError:
            return await self._record_probe_failure(
                connector,
                checked_at=checked_at,
                latency_ms=_elapsed_ms(started),
                error_code="credentials_unreadable",
            )

        try:
            result = await self.probe.probe(connector, credentials)
        except StorageConnectorProbeError as exc:
            return await self._record_probe_failure(
                connector,
                checked_at=checked_at,
                latency_ms=_elapsed_ms(started),
                error_code=exc.code,
            )

        latency_ms = _elapsed_ms(started)
        await self.connector_repo.update_by_connector_id(
            connector.connector_id,
            {
                "status": StorageConnectorStatus.HEALTHY.value,
                "last_checked_at": checked_at,
                "last_error_code": None,
                "last_latency_ms": latency_ms,
                "capacity_total_bytes": result.capacity_total_bytes,
                "capacity_available_bytes": result.capacity_available_bytes,
            },
        )
        return StorageConnectorTestResponse(
            connector_id=connector.connector_id,
            kind=StorageConnectorKind(connector.kind),
            status=StorageConnectorStatus.HEALTHY,
            checked_at=checked_at,
            latency_ms=latency_ms,
            capacity_total_bytes=result.capacity_total_bytes,
            capacity_available_bytes=result.capacity_available_bytes,
            capacity_used_bytes=result.capacity_used_bytes,
        )

    async def _record_probe_failure(
        self,
        connector: StorageConnectorORM,
        *,
        checked_at: datetime,
        latency_ms: float,
        error_code: str,
        status: StorageConnectorStatus = StorageConnectorStatus.UNHEALTHY,
    ) -> StorageConnectorTestResponse:
        await self.connector_repo.update_by_connector_id(
            connector.connector_id,
            {
                "status": status.value,
                "last_checked_at": checked_at,
                "last_error_code": error_code,
                "last_latency_ms": latency_ms,
                "capacity_total_bytes": None,
                "capacity_available_bytes": None,
            },
        )
        return StorageConnectorTestResponse(
            connector_id=connector.connector_id,
            kind=StorageConnectorKind(connector.kind),
            status=status,
            checked_at=checked_at,
            latency_ms=latency_ms,
            error_code=error_code,
        )

    async def _new_connector_id(self) -> str:
        while True:
            connector_id = f"storage_{uuid.uuid4().hex[:16]}"
            if await self.connector_repo.get_by_connector_id(connector_id) is None:
                return connector_id

    async def _require_node(self, node_id: str) -> None:
        if await self.node_repo.get_by_node_id(node_id) is None:
            raise StorageConnectorNodeNotFoundError

    def _response(self, connector: StorageConnectorORM) -> StorageConnectorResponse:
        total = connector.capacity_total_bytes
        available = connector.capacity_available_bytes
        used = max(total - available, 0) if total is not None and available is not None else None
        return StorageConnectorResponse(
            id=connector.id,
            connector_id=connector.connector_id,
            name=connector.name,
            kind=StorageConnectorKind(connector.kind),
            endpoint_url=connector.endpoint_url,
            bucket=connector.bucket,
            base_path=connector.base_path,
            region=connector.region,
            node_id=connector.node_id,
            enabled=connector.enabled,
            verify_tls=connector.verify_tls,
            egress_allow_cidrs=_decode_json_string_list(
                connector.egress_allow_cidrs_json
            ),
            egress_allow_hostnames=_decode_json_string_list(
                connector.egress_allow_hostnames_json
            ),
            status=StorageConnectorStatus(connector.status),
            last_checked_at=connector.last_checked_at,
            last_error_code=connector.last_error_code,
            last_latency_ms=connector.last_latency_ms,
            capacity_total_bytes=total,
            capacity_available_bytes=available,
            capacity_used_bytes=used,
            has_credentials=bool(connector.credentials_encrypted),
            metadata=_decode_json_object(connector.metadata_json),
            created_at=connector.created_at,
            updated_at=connector.updated_at,
        )


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)


def _encode_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _decode_json_object(value: Optional[str]) -> dict[str, Any]:
    if not value:
        return {}
    try:
        decoded = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _decode_json_string_list(value: Optional[str]) -> list[str]:
    if not value:
        return []
    try:
        decoded = json.loads(value)
    except (TypeError, ValueError):
        return []
    if not isinstance(decoded, list) or any(not isinstance(item, str) for item in decoded):
        return []
    return decoded
