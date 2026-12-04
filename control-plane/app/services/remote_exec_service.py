"""
Remote root execution service.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import uuid
import shlex
from datetime import datetime, timedelta
from typing import List, Optional

from app.core.config import settings
from app.models.remote_exec import RemoteExecAgentTask, RemoteExecCreate, RemoteExecResult, RemoteExecTaskORM, RemoteExecTaskResponse
from app.repositories.node_repo import NodeRepository
from app.repositories.remote_exec_repo import RemoteExecRepository


class NodeRemoteExecDisabledError(RuntimeError):
    pass


class RemoteExecConflictError(RuntimeError):
    """The task was already settled or its result cannot be replayed."""


class RemoteExecService:
    MAX_RESULT_BYTES = 256 * 1024
    AGENT_UPGRADE_COMMAND = r'''set -eu
runner="/tmp/vpsagg-agent-upgrade-runner-$$.sh"
cat >"$runner" <<'VPSAGG_UPGRADE'
#!/usr/bin/env bash
set -euo pipefail
endpoint=""
if [ -f /etc/vpsaggregation-agent/config.json ]; then
  endpoint="$(python3 -c 'import json; print(json.load(open("/etc/vpsaggregation-agent/config.json")).get("endpoint",""))' 2>/dev/null || true)"
elif [ -f /etc/vpsagg/node.env ]; then
  . /etc/vpsagg/node.env
  endpoint="${CONTROL_PLANE_URL:-}"
fi
if [ -z "$endpoint" ]; then
  echo "Unable to determine control-plane endpoint for upgrade." >&2
  exit 1
fi
control_base="${endpoint%/api}"
run_id="${BASHPID:-$$}"
installer="/tmp/vpsagg-install-node-$run_id.sh"
cleanup() { rm -f "$installer" "$0"; }
trap cleanup EXIT
curl -fsSL "$control_base/install-node.sh" -o "$installer"
chmod 0700 "$installer"
bash "$installer" -e "$endpoint" --reconfigure
VPSAGG_UPGRADE
chmod 0700 "$runner"
scheduled=false
if command -v systemd-run >/dev/null 2>&1 && \
  command -v timeout >/dev/null 2>&1 && \
  timeout 8s systemd-run --unit="vpsagg-agent-upgrade-$(date +%s)-$$" --on-active=2s /bin/bash "$runner" >/dev/null; then
  scheduled=true
fi
if [ "$scheduled" != "true" ]; then
  nohup /bin/bash -c "sleep 2; exec /bin/bash '$runner'" >/var/log/vpsagg-agent-upgrade.log 2>&1 </dev/null &
fi
printf 'upgrade scheduled\n'
'''

    def __init__(self, task_repo: RemoteExecRepository, node_repo: NodeRepository):
        self.task_repo = task_repo
        self.node_repo = node_repo

    async def create_task(self, node_id: str, payload: RemoteExecCreate, created_by: str = "admin") -> Optional[RemoteExecTaskResponse]:
        self._require_enabled()
        await self._require_node_enabled(node_id)
        return await self._create_task(node_id, payload.command, payload.timeout_seconds, created_by=created_by)

    async def create_asset_audit_task(
        self,
        node_id: str,
        command: str,
        timeout_seconds: int = 90,
        *,
        require_known_node: bool = True,
    ) -> Optional[RemoteExecTaskResponse]:
        return await self._create_task(
            node_id,
            command,
            timeout_seconds,
            created_by="asset-audit",
            require_known_node=require_known_node,
        )

    async def create_network_probe_bootstrap_task(
        self,
        node_id: str,
        *,
        target_address: str,
        packet_count: int,
        timeout_seconds: int,
    ) -> Optional[RemoteExecTaskResponse]:
        """Queue one fixed, read-only Overlay probe without arbitrary command input."""
        self._require_enabled()
        await self._require_node_enabled(node_id)
        target = shlex.quote(target_address)
        count = int(packet_count)
        timeout = int(timeout_seconds)
        command = f"""set -eu
printf 'captured_at='; date -u +%FT%TZ
printf 'source_hostname='; hostname
printf 'source_overlay_ip='; tailscale ip -4 | head -1
printf '%s\n' '--- tailscale-path ---'
tailscale ping --c {count} --until-direct=false --timeout {timeout}s {target}
printf '%s\n' '--- icmp-summary ---'
ping -q -c {count} -W {timeout} {target}
printf '%s\n' '--- netcheck ---'
tailscale netcheck --format=json
"""
        return await self._create_task(
            node_id,
            command,
            min(120, count * (timeout + 2) + 25),
            created_by="network-probe-bootstrap",
        )

    async def create_agent_upgrade_task(
        self,
        node_id: str,
        *,
        created_by: str = "agent-upgrade",
        managed_enrollment_id: str | None = None,
    ) -> Optional[RemoteExecTaskResponse]:
        self._require_enabled()
        node = await self.node_repo.get_by_node_id(node_id)
        if not node:
            return None
        await self._require_node_enabled(node_id)
        if not getattr(node, "auto_update_enabled", False):
            raise NodeRemoteExecDisabledError(f"Automatic updates are disabled for node {node_id}")
        return await self._create_task(
            node_id,
            self.AGENT_UPGRADE_COMMAND,
            30,
            created_by=created_by,
            managed_enrollment_id=managed_enrollment_id,
        )

    async def _create_task(
        self,
        node_id: str,
        command: str,
        timeout_seconds: int,
        *,
        created_by: str,
        require_known_node: bool = True,
        managed_enrollment_id: str | None = None,
    ) -> Optional[RemoteExecTaskResponse]:
        node = await self.node_repo.get_by_node_id(node_id) if require_known_node else True
        if not node:
            return None
        task = await self.task_repo.create(
            task_id=f"rex_{uuid.uuid4().hex[:16]}",
            node_id=node_id,
            command=command,
            timeout_seconds=timeout_seconds,
            status="queued",
            created_by=created_by,
            managed_enrollment_id=managed_enrollment_id,
        )
        return self._to_response(task)

    async def list_tasks(self, node_id: str, limit: int = 50) -> List[RemoteExecTaskResponse]:
        tasks = await self.task_repo.list_for_node(node_id, limit=limit)
        return [self._to_response(task) for task in tasks]

    async def get_task(self, task_id: str) -> Optional[RemoteExecTaskResponse]:
        task = await self.task_repo.get_by_task_id(task_id)
        return self._to_response(task) if task else None

    async def resolve_node_alias(self, node_id: str) -> Optional[str]:
        node = await self.node_repo.get_by_agent_alias(node_id)
        return node.node_id if node else None

    async def expire_stale_running_tasks(self, *, max_age_seconds: int) -> int:
        return await self.task_repo.expire_stale_running(max_age_seconds=max_age_seconds)

    async def claim_next(self, node_id: str) -> Optional[RemoteExecAgentTask]:
        if not settings.remote_exec.enabled and self.task_repo is None:
            self._require_enabled()
        node = await self.node_repo.get_by_node_id(node_id)
        if (
            not node
            or not getattr(node, "remote_exec_enabled", False)
            or str(getattr(getattr(node, "status", None), "value", getattr(node, "status", "")))
            in {"draft", "disabled", "draining"}
        ):
            return None
        created_by = None if settings.remote_exec.enabled else "asset-audit"
        claim_token = f"vpsrex.v1.{secrets.token_urlsafe(48)}"
        claim_expires_at = datetime.utcnow() + timedelta(minutes=10)
        task = await self.task_repo.claim_next(
            node_id,
            claim_token_hash=hashlib.sha256(claim_token.encode("utf-8")).hexdigest(),
            claim_expires_at=claim_expires_at,
            created_by=created_by,
        )
        if not task:
            return None
        return RemoteExecAgentTask(
            task_id=task.task_id,
            command_b64=base64.b64encode(task.command.encode("utf-8")).decode("ascii"),
            timeout_seconds=task.timeout_seconds,
            claim_token=claim_token,
            claim_expires_at=claim_expires_at,
        )

    async def finish_task(self, task_id: str, result: RemoteExecResult) -> Optional[RemoteExecTaskResponse]:
        existing = await self.task_repo.get_by_task_id(task_id)
        if existing is None:
            return None
        if not settings.remote_exec.enabled and getattr(existing, "created_by", None) != "asset-audit":
            self._require_enabled()
        stdout = self._decode_b64(result.stdout_b64)
        stderr = self._decode_b64(result.stderr_b64)
        claim_token = result.claim_token
        claim_token_hash = (
            hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
            if claim_token
            else None
        )
        stored_claim_hash = getattr(existing, "claim_token_hash", None)
        if stored_claim_hash:
            if claim_token_hash is None and getattr(existing, "created_by", None) == "asset-audit":
                # Read-only inventory probes predate claim-bound results on a
                # few enrolled bash Agents.  They authenticate with the exact
                # node token but omit the newly returned claim field.  Keep a
                # deliberately narrow bridge for server-authored asset-audit
                # rows only; administrator commands still require possession
                # of the one-time claim and a supplied wrong claim always
                # fails closed.
                claim_token_hash = stored_claim_hash
            elif not claim_token_hash or not secrets.compare_digest(stored_claim_hash, claim_token_hash):
                raise RemoteExecConflictError("remote execution claim is invalid")
        elif (
            getattr(existing, "status", None) == "running"
            and getattr(existing, "created_by", None) != "asset-audit"
        ):
            # Rows created before the claim-bound schema cannot safely accept a
            # regular remote result.  Keep the narrowly-scoped asset-audit
            # compatibility path read-only and force all administrator tasks
            # through a durable one-time claim.
            raise RemoteExecConflictError("remote execution claim is unavailable")
        values = {
            "exit_code": result.exit_code,
            "stdout": stdout[-self.MAX_RESULT_BYTES:] if stdout else stdout,
            "stderr": stderr[-self.MAX_RESULT_BYTES:] if stderr else stderr,
            "error": result.error,
        }
        result_digest = hashlib.sha256(
            json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        if getattr(existing, "status", None) == "finished":
            stored_digest = getattr(existing, "result_digest", None)
            if stored_digest and secrets.compare_digest(stored_digest, result_digest):
                return self._to_response(existing)
            raise RemoteExecConflictError("Remote execution task already has a different result")
        claim_expires_at = getattr(existing, "claim_expires_at", None)
        if (
            claim_expires_at is not None
            and claim_expires_at <= datetime.utcnow()
        ):
            raise RemoteExecConflictError("remote execution claim has expired")
        task = await self.task_repo.finish(
            task_id,
            values,
            claim_token_hash=claim_token_hash,
            result_digest=result_digest,
        )
        if task is None:
            current = await self.task_repo.get_by_task_id(task_id)
            if current is not None and getattr(current, "status", None) == "finished":
                if getattr(current, "result_digest", None) and secrets.compare_digest(
                    current.result_digest,
                    result_digest,
                ):
                    return self._to_response(current)
                raise RemoteExecConflictError("Remote execution task already has a different result")
        return self._to_response(task) if task else None

    def _decode_b64(self, value: Optional[str]) -> Optional[str]:
        if not value:
            return None
        if len(value) > RemoteExecResult.MAX_OUTPUT_B64_CHARS:
            raise RemoteExecConflictError("remote execution result is too large")
        try:
            decoded = base64.b64decode(value.encode("ascii"), validate=True)
            if len(decoded) > self.MAX_RESULT_BYTES:
                raise RemoteExecConflictError("remote execution result is too large")
            return decoded.decode("utf-8", errors="replace")
        except RemoteExecConflictError:
            raise
        except (ValueError, TypeError, UnicodeEncodeError):
            raise RemoteExecConflictError("remote execution result encoding is invalid") from None

    def _require_enabled(self) -> None:
        if not settings.remote_exec.enabled:
            raise RuntimeError("Remote execution is disabled")

    async def _require_node_enabled(self, node_id: str) -> None:
        node = await self.node_repo.get_by_node_id(node_id)
        if node is None:
            return
        if not getattr(node, "remote_exec_enabled", False):
            raise NodeRemoteExecDisabledError(f"Remote execution is disabled for node {node_id}")
        status = str(getattr(getattr(node, "status", None), "value", getattr(node, "status", "")))
        if status in {"draft", "disabled", "draining"}:
            raise NodeRemoteExecDisabledError(
                f"Remote execution is unavailable while node {node_id} is {status}"
            )

    def _to_response(self, task: RemoteExecTaskORM) -> RemoteExecTaskResponse:
        return RemoteExecTaskResponse.model_validate(task)
