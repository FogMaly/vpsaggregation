"""Safe DNS/TLS preflight and persisted domain-draft orchestration."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import ipaddress
import hashlib
import json
import socket
import ssl
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from app.core.network_domain_config import (
    NetworkDomainAutomationSettings,
    network_domain_settings,
)
from app.core.network_domain_credentials import (
    NetworkDomainCredentialCipher,
    NetworkDomainCredentialConfigurationError,
)
from app.core.config import settings
from app.core.overlay_config import OverlaySettings, overlay_settings
from app.models.network_domain import (
    DomainPreflightCheck,
    DomainPreflightResult,
    CloudflareCredentialStatus,
    CloudflareCredentialWrite,
    NetworkDomainDraft,
    NetworkDomainDraftResponse,
    NetworkDomainActivationApply,
    NetworkDomainActivationORM,
    NetworkDomainActivationResponse,
    NetworkDomainDNSApply,
    NetworkDomainDNSMutationORM,
    NetworkDomainDNSMutationResponse,
    NetworkDomainDNSPlan,
    NetworkDomainState,
    NetworkDomainStatus,
    normalize_network_domain,
)
from app.repositories.network_domain_repo import NetworkDomainRepository
from app.services.cloudflare_dns_provider import (
    CloudflareDNSProvider,
    CloudflareDNSProviderError,
)


Resolver = Callable[[str], Awaitable[list[str]]]
TLSProbe = Callable[[str, list[str]], Awaitable[tuple[bool, str]]]
CredentialVerifier = Callable[[str, str], Awaitable[str]]
DNSProviderFactory = Callable[[str], CloudflareDNSProvider]
HeadscaleProbe = Callable[[str], Awaitable[int]]


class CloudflareCredentialVerificationError(ValueError):
    pass


class NetworkDomainDNSReconciliationError(RuntimeError):
    """Bounded DNS recovery failure; provider details never cross the API."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        mutation_id: str | None = None,
    ) -> None:
        self.code = code
        self.mutation_id = mutation_id
        super().__init__(message)


class NetworkDomainActivationError(RuntimeError):
    """Bounded public activation failure; raw provider errors never escape."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        activation_id: str | None = None,
    ) -> None:
        self.code = code
        self.activation_id = activation_id
        super().__init__(message)


class NetworkDomainService:
    DNS_RECONCILABLE_STATES = frozenset(
        {"pending", "provider_applied", "reconciliation_required"}
    )
    ACTIVATION_LEASE_SECONDS = 120
    ACTIVATION_HEADSCALE_READBACK_ATTEMPTS = 3
    ACTIVATION_HEADSCALE_RETRY_DELAY_SECONDS = 0.25
    _RETRIABLE_HEADSCALE_READBACK_ERRORS = frozenset(
        {
            "headscale_timeout",
            "headscale_unavailable",
            "headscale_readback_failed",
        }
    )

    def __init__(
        self,
        repository: NetworkDomainRepository | None = None,
        *,
        config: NetworkDomainAutomationSettings = network_domain_settings,
        overlay: OverlaySettings = overlay_settings,
        resolver: Resolver | None = None,
        tls_probe: TLSProbe | None = None,
        credential_verifier: CredentialVerifier | None = None,
        credential_cipher: NetworkDomainCredentialCipher | None = None,
        dns_provider_factory: DNSProviderFactory | None = None,
        headscale_probe: HeadscaleProbe | None = None,
        headscale_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.repository = repository
        self.config = config
        self.overlay = overlay
        self._resolver = resolver or self._resolve_addresses
        self._tls_probe = tls_probe or self._probe_tls
        self._credential_verifier = credential_verifier or self._verify_cloudflare_credential
        self._credential_cipher = credential_cipher
        self._dns_provider_factory = dns_provider_factory or CloudflareDNSProvider
        self._headscale_probe = headscale_probe or self._probe_headscale_nodes
        self._headscale_transport = headscale_transport

    async def _verify_cloudflare_credential(self, token: str, domain: str) -> str:
        import httpx

        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=6.0, trust_env=False) as client:
                verified = await client.get(
                    "https://api.cloudflare.com/client/v4/user/tokens/verify",
                    headers=headers,
                )
                zones = await client.get(
                    "https://api.cloudflare.com/client/v4/zones",
                    headers=headers,
                    params={"per_page": 50},
                )
        except httpx.HTTPError:
            raise CloudflareCredentialVerificationError(
                "Cloudflare credential verification is unavailable"
            ) from None
        if verified.status_code != 200 or zones.status_code != 200:
            raise CloudflareCredentialVerificationError(
                "Cloudflare rejected the token or its Zone Read permission"
            )
        try:
            verify_body = verified.json()
            zone_body = zones.json()
            active = verify_body["success"] and verify_body["result"]["status"] == "active"
            names = [str(item["name"]).lower() for item in zone_body["result"]]
        except (KeyError, TypeError, ValueError):
            active, names = False, []
        matching = sorted(
            (name for name in names if domain == name or domain.endswith(f".{name}")),
            key=len,
            reverse=True,
        )
        if not active or not matching:
            raise CloudflareCredentialVerificationError(
                "Token is not active or cannot read the selected domain zone"
            )
        return matching[0]

    async def _resolve_addresses(self, domain: str) -> list[str]:
        loop = asyncio.get_running_loop()
        records = await loop.getaddrinfo(
            domain,
            443,
            type=socket.SOCK_STREAM,
            proto=socket.IPPROTO_TCP,
        )
        return sorted({str(ipaddress.ip_address(item[4][0])) for item in records})

    async def _probe_tls(self, domain: str, addresses: list[str]) -> tuple[bool, str]:
        context = ssl.create_default_context()
        last_error = "没有可用的公网地址"
        for address in addresses:
            if not ipaddress.ip_address(address).is_global:
                continue
            writer = None
            try:
                _reader, writer = await asyncio.open_connection(
                    address,
                    443,
                    ssl=context,
                    server_hostname=domain,
                )
                ssl_object = writer.get_extra_info("ssl_object")
                version = ssl_object.version() if ssl_object else "TLS"
                return True, f"443 可达，{version} 证书与域名匹配"
            except (OSError, ssl.SSLError, asyncio.TimeoutError):
                last_error = "443 尚不可用，或当前证书与该域名不匹配"
            finally:
                if writer is not None:
                    writer.close()
                    await writer.wait_closed()
        return False, last_error

    async def _probe_headscale_nodes(self, domain: str) -> int:
        """Prove the public domain serves authenticated Headscale management.

        The request deliberately targets the desired public hostname rather
        than the separately configured management URL.  This proves DNS, SNI,
        reverse-proxy routing, TLS verification, and the API credential as one
        bounded read. Redirects are rejected so the bearer cannot leave the
        approved host.
        """
        if self.overlay.provider != "headscale":
            raise NetworkDomainActivationError(
                "headscale_not_configured",
                "Headscale control integration is not configured",
            )
        login_url = self.overlay.headscale_login_url.strip()
        parsed_login = urlsplit(login_url)
        if (
            parsed_login.scheme != "https"
            or (parsed_login.hostname or "").lower().rstrip(".") != domain
        ):
            raise NetworkDomainActivationError(
                "headscale_domain_mismatch",
                "Headscale login URL does not match the requested domain",
            )
        api_key = self.overlay.headscale_api_key.get_secret_value().strip()
        if not api_key:
            raise NetworkDomainActivationError(
                "headscale_not_configured",
                "Headscale management credential is not configured",
            )
        try:
            async with httpx.AsyncClient(
                base_url=f"https://{domain}/",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Accept": "application/json",
                    "User-Agent": "vpsaggregation-domain-activation-v1",
                },
                timeout=httpx.Timeout(self.overlay.timeout_seconds),
                verify=True,
                follow_redirects=False,
                trust_env=False,
                transport=self._headscale_transport,
            ) as client:
                content = bytearray()
                async with client.stream("GET", "api/v1/node") as response:
                    if response.status_code in {401, 403}:
                        raise NetworkDomainActivationError(
                            "headscale_auth_failed",
                            "Headscale rejected the management credential",
                        )
                    if response.status_code >= 400 or response.is_redirect:
                        raise NetworkDomainActivationError(
                            "headscale_readback_failed",
                            "Headscale authenticated read-back failed",
                        )
                    async for chunk in response.aiter_bytes():
                        if len(content) + len(chunk) > 10 * 1024 * 1024:
                            raise NetworkDomainActivationError(
                                "headscale_response_invalid",
                                "Headscale returned an invalid node inventory",
                            )
                        content.extend(chunk)
        except httpx.TimeoutException:
            raise NetworkDomainActivationError(
                "headscale_timeout",
                "Headscale authenticated read-back timed out",
            ) from None
        except httpx.RequestError:
            raise NetworkDomainActivationError(
                "headscale_unavailable",
                "Headscale authenticated read-back is unavailable",
            ) from None
        try:
            body = json.loads(content.decode("utf-8"))
            nodes = body["nodes"]
        except (KeyError, TypeError, ValueError, UnicodeError):
            raise NetworkDomainActivationError(
                "headscale_response_invalid",
                "Headscale returned an invalid node inventory",
            ) from None
        if not isinstance(nodes, list) or len(nodes) > 10_000:
            raise NetworkDomainActivationError(
                "headscale_response_invalid",
                "Headscale returned an invalid node inventory",
            )
        return len(nodes)

    async def preflight(self, draft: NetworkDomainDraft) -> DomainPreflightResult:
        checked_at = datetime.now(timezone.utc)
        checks = [
            DomainPreflightCheck(
                key="domain_syntax",
                label="域名格式",
                status="pass",
                detail="域名格式可用于 DNS 和 TLS",
            )
        ]
        try:
            addresses = await asyncio.wait_for(
                self._resolver(draft.domain),
                timeout=self.config.preflight_timeout_seconds,
            )
        except (OSError, socket.gaierror, asyncio.TimeoutError):
            addresses = []

        public_addresses = [
            value for value in addresses if ipaddress.ip_address(value).is_global
        ]
        if addresses:
            checks.append(
                DomainPreflightCheck(
                    key="dns_resolves",
                    label="DNS 解析",
                    status="pass",
                    detail=f"解析到 {', '.join(addresses)}",
                )
            )
        else:
            checks.append(
                DomainPreflightCheck(
                    key="dns_resolves",
                    label="DNS 解析",
                    status="pending",
                    detail="还没有 A/AAAA 记录；可以先保存草稿，再由部署流程创建",
                )
            )

        unsafe_addresses = sorted(set(addresses) - set(public_addresses))
        checks.append(
            DomainPreflightCheck(
                key="public_target",
                label="公网目标",
                status="fail" if unsafe_addresses else ("pass" if addresses else "pending"),
                detail=(
                    f"拒绝指向内网或保留地址：{', '.join(unsafe_addresses)}"
                    if unsafe_addresses
                    else "解析结果仅包含公网地址"
                    if addresses
                    else "等待 DNS 记录"
                ),
            )
        )

        expected = set(self.config.expected_target_ips)
        if expected:
            matches = sorted(expected.intersection(public_addresses))
            checks.append(
                DomainPreflightCheck(
                    key="target_matches",
                    label="目标 VPS",
                    # A public but different target is a remediable desired-state
                    # mismatch. It must not deadlock the workflow before the
                    # administrator can save a draft and provide DNS authority.
                    status="pass" if matches else "pending",
                    detail=(
                        f"已指向控制面目标 {', '.join(matches)}"
                        if matches
                        else f"保存草稿后由系统修正为 {', '.join(sorted(expected))}"
                    ),
                )
            )
        else:
            checks.append(
                DomainPreflightCheck(
                    key="target_matches",
                    label="目标 VPS",
                    status="pending",
                    detail="部署端尚未登记允许的公网目标 IP",
                )
            )

        if public_addresses and not unsafe_addresses:
            try:
                tls_ok, tls_detail = await asyncio.wait_for(
                    self._tls_probe(draft.domain, public_addresses),
                    timeout=self.config.preflight_timeout_seconds,
                )
            except (OSError, ssl.SSLError, asyncio.TimeoutError):
                tls_ok, tls_detail = False, "443 探测超时或 TLS 握手失败"
            checks.append(
                DomainPreflightCheck(
                    key="tls_443",
                    label="HTTPS / 443",
                    status="pass" if tls_ok else "pending",
                    detail=tls_detail,
                )
            )
        else:
            checks.append(
                DomainPreflightCheck(
                    key="tls_443",
                    label="HTTPS / 443",
                    status="pending",
                    detail="DNS 指向公网目标后才能验证证书",
                )
            )

        checks.append(
            DomainPreflightCheck(
                key="cloudflare_proxy",
                label="Cloudflare 代理",
                status="manual" if draft.dns_provider == "cloudflare" else "pass",
                detail=(
                    "Headscale 记录必须使用 DNS only（灰云），启用前会再次校验"
                    if draft.dns_provider == "cloudflare"
                    else "手工 DNS 模式不使用 Cloudflare 代理"
                ),
            )
        )
        ready = not any(check.status == "fail" for check in checks)
        return DomainPreflightResult(
            domain=draft.domain,
            checked_at=checked_at,
            addresses=addresses,
            ready_for_draft=ready,
            checks=checks,
        )

    def _runtime(self) -> tuple[str | None, str | None]:
        value = self.overlay.headscale_login_url.strip()
        if not value:
            return None, None
        parsed = urlsplit(value)
        return parsed.hostname, value

    @staticmethod
    def _activation_response(
        row: NetworkDomainActivationORM | None,
    ) -> NetworkDomainActivationResponse | None:
        if row is None:
            return None
        # Intentionally omit actor, evidence_json, target details, and all
        # provider responses. The status API exposes only bounded progress.
        return NetworkDomainActivationResponse(
            activation_id=row.activation_id,
            domain=row.domain,
            config_revision=row.config_revision,
            state=row.state,
            stage=row.stage,
            error_code=row.error_code,
            attempts=row.attempts,
            created_at=row.created_at,
            updated_at=row.updated_at,
            completed_at=row.completed_at,
        )

    def _status_from_row(
        self,
        row,
        activation: NetworkDomainActivationORM | None = None,
    ) -> NetworkDomainStatus:
        runtime_domain, runtime_url = self._runtime()
        preflight = None
        if row is not None and row.last_preflight_json:
            try:
                preflight = DomainPreflightResult.model_validate_json(row.last_preflight_json)
            except (ValueError, TypeError):
                preflight = None
        blockers: list[str] = []
        if not self.config.expected_target_ips:
            blockers.append("部署端尚未登记控制面公网 IP")
        if not self.config.automation_enabled:
            blockers.append("受限权限部署助手尚未启用")
        if row is not None:
            if row.dns_provider != "cloudflare":
                blockers.append("自动激活要求 Cloudflare DNS 权威读回")
            elif not getattr(row, "dns_credential_ciphertext", None) or not getattr(
                row, "dns_credential_zone", None
            ):
                blockers.append("尚未保存可验证当前 Zone 的 DNS 凭据")
        is_active = bool(row is not None and row.state == NetworkDomainState.ACTIVE.value)
        if is_active and runtime_domain != row.desired_domain:
            blockers.append("运行中的 Headscale 登录域名与已激活域名不一致")
        return NetworkDomainStatus(
            runtime_domain=runtime_domain,
            runtime_login_url=runtime_url,
            desired_domain=row.desired_domain if row is not None else None,
            dns_provider=row.dns_provider if row is not None else None,
            state=row.state if row is not None else "not_configured",
            revision=row.revision if row is not None else None,
            last_preflight=preflight,
            automation_available=self.config.automation_enabled,
            expected_target_ips=list(self.config.expected_target_ips),
            credential_configured=bool(
                row is not None and getattr(row, "dns_credential_ciphertext", None)
            ),
            credential_hint=getattr(row, "dns_credential_hint", None),
            credential_zone=getattr(row, "dns_credential_zone", None),
            credential_saved_at=getattr(row, "credential_saved_at", None),
            activation=self._activation_response(activation),
            activation_blockers=blockers,
            updated_at=row.updated_at if row is not None else None,
        )

    async def status(self) -> NetworkDomainStatus:
        if self.repository is None:
            return self._status_from_row(None)
        row = await self.repository.get()
        activation = await self.repository.latest_activation()
        return self._status_from_row(row, activation)

    async def save_draft(
        self,
        draft: NetworkDomainDraft,
        *,
        actor: str,
        expected_revision: int | None,
    ) -> NetworkDomainDraftResponse:
        if self.repository is None:
            raise RuntimeError("network domain repository is required")
        if await self.repository.active_activation() is not None:
            raise ValueError("network domain activation requires reconciliation first")
        result = await self.preflight(draft)
        if not result.ready_for_draft:
            raise ValueError("domain preflight found an unsafe DNS target")
        row = await self.repository.save_draft(
            domain=draft.domain,
            dns_provider=draft.dns_provider,
            preflight_json=result.model_dump_json(),
            checked_at=result.checked_at,
            actor=actor,
            expected_revision=expected_revision,
        )
        return NetworkDomainDraftResponse(**self._status_from_row(row).model_dump())

    async def save_cloudflare_credential(
        self,
        payload: CloudflareCredentialWrite,
        *,
        actor: str,
    ) -> CloudflareCredentialStatus:
        if self.repository is None:
            raise RuntimeError("network domain repository is required")
        if await self.repository.active_activation() is not None:
            raise ValueError("network domain activation requires reconciliation first")
        row = await self.repository.get()
        if row is None or row.dns_provider != "cloudflare":
            raise ValueError("save a Cloudflare network-domain draft first")
        if (
            row.desired_domain != payload.domain
            or row.revision != payload.expected_revision
        ):
            raise ValueError("network domain draft changed before credential verification")
        token = payload.api_token.get_secret_value()
        zone = await self._credential_verifier(token, row.desired_domain)
        cipher = self._credential_cipher or NetworkDomainCredentialCipher()
        stored = await self.repository.save_credential(
            expected_domain=row.desired_domain,
            expected_revision=payload.expected_revision,
            ciphertext=cipher.encrypt(token),
            digest=hashlib.sha256(token.encode("utf-8")).hexdigest(),
            hint=f"...{token[-4:]}",
            zone=zone,
            actor=actor,
        )
        if stored is None:
            raise ValueError("network domain draft changed during token verification")
        return CloudflareCredentialStatus(
            hint=stored.dns_credential_hint or "stored",
            zone=stored.dns_credential_zone or zone,
            saved_at=stored.credential_saved_at or datetime.utcnow(),
        )

    async def _dns_context(self):
        if self.repository is None:
            raise RuntimeError("network domain repository is required")
        row = await self.repository.get()
        if (
            row is None
            or row.dns_provider != "cloudflare"
            or not row.dns_credential_ciphertext
            or not row.dns_credential_zone
        ):
            raise ValueError("Cloudflare domain credential is not configured")
        addresses = sorted(
            value
            for value in self.config.expected_target_ips
            if ipaddress.ip_address(value).version == 4
        )
        if len(addresses) != 1:
            raise ValueError("exactly one public IPv4 deployment target is required")
        cipher = self._credential_cipher or NetworkDomainCredentialCipher()
        token = cipher.decrypt(row.dns_credential_ciphertext)
        provider = self._dns_provider_factory(token)
        zone_id = await provider.zone_id(row.dns_credential_zone)
        records = await provider.records(zone_id, name=row.desired_domain, record_type="A")
        return row, provider, zone_id, records, addresses[0]

    @staticmethod
    def _public_records(records) -> list[dict]:
        return [
            {
                "record_id": item.record_id,
                "name": item.name,
                "type": item.record_type,
                "content": item.content,
                "proxied": item.proxied,
                "ttl": item.ttl,
            }
            for item in records
        ]

    async def dns_plan(self) -> NetworkDomainDNSPlan:
        row, _provider, _zone_id, records, address = await self._dns_context()
        if len(records) > 1:
            action = "reconciliation_required"
        elif not records:
            action = "create"
        elif records[0].content == address and not records[0].proxied:
            action = "none"
        else:
            action = "update"
        return NetworkDomainDNSPlan(
            domain=row.desired_domain,
            zone=row.dns_credential_zone,
            desired_content=address,
            observed=self._public_records(records),
            action=action,
            ready=action != "reconciliation_required",
        )

    @staticmethod
    def _dns_mutation_response(row: NetworkDomainDNSMutationORM) -> NetworkDomainDNSMutationResponse:
        return NetworkDomainDNSMutationResponse(
            mutation_id=row.mutation_id,
            domain=row.domain,
            zone=row.zone,
            desired_content=row.desired_content,
            desired_proxied=row.desired_proxied,
            state=row.state,
            error_code=row.error_code,
            attempts=row.attempts,
            created_at=row.created_at,
            updated_at=row.updated_at,
            completed_at=row.completed_at,
        )

    async def apply_dns(
        self,
        payload: NetworkDomainDNSApply,
        *,
        actor: str,
    ) -> NetworkDomainDNSMutationResponse:
        if self.repository is None:
            raise RuntimeError("network domain repository is required")
        # A stored Cloudflare credential is not, by itself, permission to
        # mutate DNS.  Keep the deployment-side feature flag as a server-side
        # fail-closed gate; the UI may still show a read-only plan while an
        # operator prepares the controlled change window.
        if not self.config.automation_enabled:
            raise ValueError("DNS automation is disabled")
        prior = await self.repository.dns_mutation_by_idempotency(payload.idempotency_key)
        if prior is not None:
            if prior.state == "completed":
                return self._dns_mutation_response(prior)
            raise ValueError(f"DNS mutation {prior.mutation_id} is {prior.state}")
        active = await self.repository.active_dns_mutation()
        if active is not None:
            raise ValueError(f"DNS mutation {active.mutation_id} requires reconciliation")
        row, provider, zone_id, records, address = await self._dns_context()
        if len(records) > 1:
            raise ValueError("multiple A records require manual reconciliation")
        now = datetime.utcnow()
        mutation = NetworkDomainDNSMutationORM(
            mutation_id=f"ndm_{uuid4().hex}",
            idempotency_key=payload.idempotency_key,
            domain=row.desired_domain,
            zone=row.dns_credential_zone,
            record_type="A",
            desired_content=address,
            desired_proxied=False,
            state="pending",
            before_json=json.dumps(self._public_records(records), sort_keys=True),
            after_json="[]",
            actor=actor,
            attempts=0,
            created_at=now,
            updated_at=now,
        )
        self.repository.add(mutation)
        await self.repository.session.flush()
        # The durable operation and consumed approval commit before Cloudflare is called.
        await self.repository.commit()
        try:
            mutation.attempts += 1
            written = await provider.upsert_dns_only_a(
                zone_id,
                name=mutation.domain,
                address=address,
                existing=records,
            )
            mutation.state = "provider_applied"
            mutation.provider_record_id = written.record_id
            observed = await provider.records(zone_id, name=mutation.domain, record_type="A")
            if (
                len(observed) != 1
                or observed[0].content != address
                or observed[0].proxied
            ):
                raise CloudflareDNSProviderError("Cloudflare DNS read-back mismatch")
            mutation.after_json = json.dumps(self._public_records(observed), sort_keys=True)
            mutation.state = "completed"
            mutation.completed_at = datetime.utcnow()
            mutation.updated_at = mutation.completed_at
            await self.repository.session.flush()
            await self.repository.commit()
        except CloudflareDNSProviderError:
            mutation.state = (
                "reconciliation_required"
                if mutation.provider_record_id
                else "failed"
            )
            mutation.error_code = (
                "provider_readback_failed"
                if mutation.provider_record_id
                else "provider_write_failed"
            )
            mutation.updated_at = datetime.utcnow()
            await self.repository.session.flush()
            await self.repository.commit()
            raise
        except Exception:
            await self.repository.session.rollback()
            from sqlalchemy import select
            from app.core.db import async_session_factory, commit_with_mutation_audit

            async with async_session_factory() as recovery:
                recovered = (
                    await recovery.execute(
                        select(NetworkDomainDNSMutationORM)
                        .where(NetworkDomainDNSMutationORM.mutation_id == mutation.mutation_id)
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if recovered is not None:
                    recovered.state = "reconciliation_required"
                    recovered.error_code = "database_commit_failed"
                    recovered.updated_at = datetime.utcnow()
                    await commit_with_mutation_audit(recovery, include_unbound=False)
            raise CloudflareDNSProviderError(
                "Cloudflare changed DNS but local reconciliation is required"
            ) from None
        return self._dns_mutation_response(mutation)

    @staticmethod
    def _dns_reconciliation_contract(
        mutation: NetworkDomainDNSMutationORM,
    ) -> dict[str, Any]:
        return {
            "mutation_id": mutation.mutation_id,
            "domain": mutation.domain,
            "zone": mutation.zone,
            "record_type": mutation.record_type,
            "content": mutation.desired_content,
            "proxied": mutation.desired_proxied,
        }

    async def dns_reconciliation_approval_contract(
        self,
        mutation_id: str,
    ) -> tuple[str, dict[str, Any]]:
        """Bind approval to the immutable DNS intent, never current draft state."""
        if self.repository is None:
            raise RuntimeError("network domain repository is required")
        mutation = await self.repository.dns_mutation(mutation_id)
        if mutation is None:
            raise NetworkDomainDNSReconciliationError(
                "mutation_not_found",
                "Network-domain DNS mutation was not found",
                mutation_id=mutation_id,
            )
        if mutation.state not in self.DNS_RECONCILABLE_STATES:
            raise NetworkDomainDNSReconciliationError(
                "mutation_not_reconcilable",
                "Network-domain DNS mutation does not require reconciliation",
                mutation_id=mutation_id,
            )
        return mutation.mutation_id, self._dns_reconciliation_contract(mutation)

    async def _dns_provider_for_mutation(
        self,
        mutation: NetworkDomainDNSMutationORM,
    ) -> tuple[CloudflareDNSProvider, str]:
        if self.repository is None:
            raise RuntimeError("network domain repository is required")
        config_row = await self.repository.get()
        if (
            config_row is None
            or config_row.dns_provider != "cloudflare"
            or not config_row.dns_credential_ciphertext
            or not config_row.dns_credential_zone
            or config_row.dns_credential_zone.lower().rstrip(".")
            != mutation.zone.lower().rstrip(".")
        ):
            raise NetworkDomainDNSReconciliationError(
                "credential_unavailable",
                "The original Cloudflare zone credential is unavailable",
                mutation_id=mutation.mutation_id,
            )
        try:
            cipher = self._credential_cipher or NetworkDomainCredentialCipher()
            token = cipher.decrypt(config_row.dns_credential_ciphertext)
            provider = self._dns_provider_factory(token)
            zone_id = await provider.zone_id(mutation.zone)
        except (NetworkDomainCredentialConfigurationError, ValueError, TypeError):
            raise NetworkDomainDNSReconciliationError(
                "credential_unavailable",
                "The original Cloudflare zone credential is unavailable",
                mutation_id=mutation.mutation_id,
            ) from None
        except CloudflareDNSProviderError:
            raise NetworkDomainDNSReconciliationError(
                "provider_readback_failed",
                "Cloudflare DNS read-back is unavailable",
                mutation_id=mutation.mutation_id,
            ) from None
        return provider, zone_id

    @staticmethod
    def _dns_intent_matches(
        mutation: NetworkDomainDNSMutationORM,
        records: list,
    ) -> bool:
        if len(records) != 1:
            return False
        observed = records[0]
        return bool(
            observed.name.lower().rstrip(".") == mutation.domain.lower().rstrip(".")
            and observed.record_type.upper() == mutation.record_type.upper()
            and observed.content == mutation.desired_content
            and observed.proxied is mutation.desired_proxied
        )

    async def _commit_dns_reconciliation_checkpoint(
        self,
        mutation_id: str,
    ) -> None:
        if self.repository is None:
            raise RuntimeError("network domain repository is required")
        try:
            await self.repository.commit()
        except Exception:
            await self.repository.session.rollback()
            raise NetworkDomainDNSReconciliationError(
                "database_commit_failed",
                "DNS reconciliation checkpoint could not be persisted",
                mutation_id=mutation_id,
            ) from None

    async def _fail_dns_reconciliation(
        self,
        mutation: NetworkDomainDNSMutationORM,
        code: str,
    ) -> None:
        mutation.state = "reconciliation_required"
        mutation.error_code = code
        mutation.updated_at = datetime.utcnow()
        await self._commit_dns_reconciliation_checkpoint(mutation.mutation_id)

    async def _complete_dns_reconciliation(
        self,
        mutation: NetworkDomainDNSMutationORM,
        records: list,
    ) -> NetworkDomainDNSMutationResponse:
        completed_at = datetime.utcnow()
        mutation.provider_record_id = records[0].record_id
        mutation.after_json = json.dumps(self._public_records(records), sort_keys=True)
        mutation.state = "completed"
        mutation.error_code = None
        mutation.updated_at = completed_at
        mutation.completed_at = completed_at
        await self._commit_dns_reconciliation_checkpoint(mutation.mutation_id)
        return self._dns_mutation_response(mutation)

    async def _reconcile_dns_mutation_once(
        self,
        mutation_id: str,
    ) -> tuple[NetworkDomainDNSMutationResponse, str]:
        if self.repository is None:
            raise RuntimeError("network domain repository is required")
        mutation = await self.repository.dns_mutation(mutation_id, for_update=True)
        if mutation is None:
            raise NetworkDomainDNSReconciliationError(
                "mutation_not_found",
                "Network-domain DNS mutation was not found",
                mutation_id=mutation_id,
            )
        if mutation.state == "completed":
            return self._dns_mutation_response(mutation), "already_completed"
        if mutation.state not in self.DNS_RECONCILABLE_STATES:
            raise NetworkDomainDNSReconciliationError(
                "mutation_not_reconcilable",
                "Network-domain DNS mutation does not require reconciliation",
                mutation_id=mutation_id,
            )
        try:
            address = ipaddress.ip_address(mutation.desired_content)
            domain = normalize_network_domain(mutation.domain)
            zone = normalize_network_domain(mutation.zone)
        except ValueError:
            await self._fail_dns_reconciliation(mutation, "invalid_intent")
            raise NetworkDomainDNSReconciliationError(
                "invalid_intent",
                "Stored DNS mutation intent is invalid",
                mutation_id=mutation_id,
            ) from None
        if (
            mutation.record_type != "A"
            or address.version != 4
            or not address.is_global
            or mutation.desired_proxied
            or domain != mutation.domain
            or zone != mutation.zone
            or not (domain == zone or domain.endswith(f".{zone}"))
        ):
            await self._fail_dns_reconciliation(mutation, "invalid_intent")
            raise NetworkDomainDNSReconciliationError(
                "invalid_intent",
                "Stored DNS mutation intent is invalid",
                mutation_id=mutation_id,
            )

        mutation.attempts += 1
        mutation.updated_at = datetime.utcnow()
        try:
            provider, zone_id = await self._dns_provider_for_mutation(mutation)
            observed = await provider.records(
                zone_id,
                name=mutation.domain,
                record_type=mutation.record_type,
            )
        except NetworkDomainDNSReconciliationError as exc:
            await self._fail_dns_reconciliation(mutation, exc.code)
            raise
        except CloudflareDNSProviderError:
            await self._fail_dns_reconciliation(mutation, "provider_readback_failed")
            raise NetworkDomainDNSReconciliationError(
                "provider_readback_failed",
                "Cloudflare DNS read-back is unavailable",
                mutation_id=mutation_id,
            ) from None

        if self._dns_intent_matches(mutation, observed):
            return (
                await self._complete_dns_reconciliation(mutation, observed),
                "readback_completed",
            )
        if not self.config.automation_enabled:
            await self._fail_dns_reconciliation(mutation, "automation_disabled")
            raise NetworkDomainDNSReconciliationError(
                "automation_disabled",
                "DNS automation is disabled",
                mutation_id=mutation_id,
            )

        try:
            written = await provider.upsert_dns_only_a(
                zone_id,
                name=mutation.domain,
                address=mutation.desired_content,
                existing=observed,
            )
        except CloudflareDNSProviderError:
            await self._fail_dns_reconciliation(mutation, "provider_write_failed")
            raise NetworkDomainDNSReconciliationError(
                "provider_write_failed",
                "Cloudflare rejected the DNS reconciliation write",
                mutation_id=mutation_id,
            ) from None

        mutation.state = "provider_applied"
        mutation.provider_record_id = written.record_id
        mutation.error_code = None
        mutation.updated_at = datetime.utcnow()
        await self._commit_dns_reconciliation_checkpoint(mutation_id)

        try:
            observed = await provider.records(
                zone_id,
                name=mutation.domain,
                record_type=mutation.record_type,
            )
        except CloudflareDNSProviderError:
            await self._fail_dns_reconciliation(mutation, "provider_readback_failed")
            raise NetworkDomainDNSReconciliationError(
                "provider_readback_failed",
                "Cloudflare DNS read-back is unavailable after write",
                mutation_id=mutation_id,
            ) from None
        if not self._dns_intent_matches(mutation, observed):
            await self._fail_dns_reconciliation(mutation, "provider_readback_mismatch")
            raise NetworkDomainDNSReconciliationError(
                "provider_readback_mismatch",
                "Cloudflare DNS read-back did not match the stored intent",
                mutation_id=mutation_id,
            )
        return (
            await self._complete_dns_reconciliation(mutation, observed),
            "replayed_completed",
        )

    async def reconcile_dns_mutation(
        self,
        mutation_id: str,
        *,
        actor: str,
        approved_contract: dict[str, Any],
    ) -> NetworkDomainDNSMutationResponse:
        if not actor.strip():
            raise NetworkDomainDNSReconciliationError(
                "actor_required",
                "An authenticated actor is required",
                mutation_id=mutation_id,
            )
        resource_id, current_contract = await self.dns_reconciliation_approval_contract(
            mutation_id
        )
        if resource_id != mutation_id or current_contract != approved_contract:
            raise NetworkDomainDNSReconciliationError(
                "approval_contract_changed",
                "DNS reconciliation target changed after approval",
                mutation_id=mutation_id,
            )
        response, _outcome = await self._reconcile_dns_mutation_once(mutation_id)
        return response

    async def reconcile_dns_mutations(
        self,
        *,
        limit: int = 10,
        actor: str = "system:network-domain-dns-reconciler",
    ) -> dict[str, Any]:
        """Reconcile one bounded batch while a caller holds the worker lease."""
        if self.repository is None:
            raise RuntimeError("network domain repository is required")
        if not 1 <= limit <= 100:
            raise ValueError("DNS reconciliation batch must be 1 to 100")
        if not actor.strip():
            raise ValueError("DNS reconciliation actor is required")
        mutation_ids = [
            row.mutation_id
            for row in await self.repository.reconcilable_dns_mutations(limit)
        ]
        report: dict[str, Any] = {
            "selected": len(mutation_ids),
            "completed": 0,
            "readback_completed": 0,
            "replayed": 0,
            "reconciliation_required": 0,
            "failed": 0,
            "missing": 0,
            "result_codes": {},
        }
        for mutation_id in mutation_ids:
            try:
                _response, outcome = await self._reconcile_dns_mutation_once(mutation_id)
            except NetworkDomainDNSReconciliationError as exc:
                result_codes = report["result_codes"]
                result_codes[exc.code] = result_codes.get(exc.code, 0) + 1
                if exc.code == "mutation_not_found":
                    report["missing"] += 1
                elif exc.code == "database_commit_failed":
                    report["failed"] += 1
                else:
                    report["reconciliation_required"] += 1
                continue
            except Exception as exc:
                await self.repository.session.rollback()
                result_code = type(exc).__name__
                result_codes = report["result_codes"]
                result_codes[result_code] = result_codes.get(result_code, 0) + 1
                report["failed"] += 1
                continue
            report["completed"] += 1
            if outcome == "replayed_completed":
                report["replayed"] += 1
            else:
                report["readback_completed"] += 1
            result_codes = report["result_codes"]
            result_codes[outcome] = result_codes.get(outcome, 0) + 1
        return report

    def _activation_target_ip(self) -> str:
        addresses = sorted(
            value
            for value in self.config.expected_target_ips
            if ipaddress.ip_address(value).version == 4
        )
        if len(addresses) != 1:
            raise NetworkDomainActivationError(
                "target_not_configured",
                "Exactly one public IPv4 activation target is required",
            )
        return addresses[0]

    async def activation_approval_contract(self) -> tuple[str, dict[str, Any]]:
        """Return the exact non-secret desired state an approval must bind."""
        if self.repository is None:
            raise RuntimeError("network domain repository is required")
        if not self.config.automation_enabled:
            raise NetworkDomainActivationError(
                "automation_disabled",
                "Network-domain activation automation is disabled",
            )
        row = await self.repository.get()
        if row is None:
            raise NetworkDomainActivationError(
                "draft_missing",
                "Save a network-domain draft before activation",
            )
        if (
            row.dns_provider != "cloudflare"
            or not row.dns_credential_ciphertext
            or not row.dns_credential_zone
        ):
            raise NetworkDomainActivationError(
                "dns_authority_missing",
                "A verified Cloudflare DNS credential is required",
            )
        target_ip = self._activation_target_ip()
        contract: dict[str, Any] = {
            "domain": row.desired_domain,
            "config_revision": row.revision,
            "target_ip": target_ip,
            "dns_record_type": "A",
            "dns_proxied": False,
            "headscale_path": "/api/v1/node",
        }
        return row.desired_domain, contract

    async def reconciliation_approval_contract(
        self,
        activation_id: str,
    ) -> tuple[str, dict[str, Any]]:
        if self.repository is None:
            raise RuntimeError("network domain repository is required")
        activation = await self.repository.activation(activation_id)
        if activation is None:
            raise NetworkDomainActivationError(
                "activation_not_found",
                "Network-domain activation was not found",
            )
        contract: dict[str, Any] = {
            "activation_id": activation.activation_id,
            "domain": activation.domain,
            "config_revision": activation.config_revision,
            "target_ip": activation.target_ip,
        }
        return activation.activation_id, contract

    @staticmethod
    def _activation_evidence(row: NetworkDomainActivationORM) -> dict[str, Any]:
        try:
            value = json.loads(row.evidence_json)
        except (TypeError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    @staticmethod
    def _checked_at() -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    async def _recover_activation_database_failure(self, activation_id: str) -> bool:
        """Persist an explicit reconciliation checkpoint after a commit error."""
        if self.repository is None:
            return False
        try:
            await self.repository.session.rollback()
            activation = await self.repository.activation(
                activation_id,
                for_update=True,
            )
            if activation is None:
                return False
            now = datetime.utcnow()
            activation.state = "reconciliation_required"
            activation.error_code = "database_commit_failed"
            activation.updated_at = now
            config_row = await self.repository.get(for_update=True)
            if (
                config_row is not None
                and config_row.desired_domain == activation.domain
                and config_row.revision == activation.config_revision
            ):
                config_row.state = NetworkDomainState.RECONCILIATION_REQUIRED.value
                config_row.updated_by = activation.actor
                config_row.updated_at = now
            await self.repository.session.flush()
            await self.repository.commit()
            return True
        except Exception:
            try:
                await self.repository.session.rollback()
            except Exception:
                pass
            return False

    async def _commit_activation_checkpoint(
        self,
        activation_id: str,
        *,
        provider_succeeded: bool,
    ) -> None:
        if self.repository is None:
            raise RuntimeError("network domain repository is required")
        try:
            await self.repository.commit()
        except Exception:
            await self._recover_activation_database_failure(activation_id)
            message = (
                "External read-back succeeded but local reconciliation is required"
                if provider_succeeded
                else "Local activation checkpoint requires reconciliation"
            )
            raise NetworkDomainActivationError(
                "database_commit_failed",
                message,
                activation_id=activation_id,
            ) from None

    async def _locked_activation_context(
        self,
        activation_id: str,
    ) -> tuple[NetworkDomainActivationORM, Any]:
        if self.repository is None:
            raise RuntimeError("network domain repository is required")
        activation = await self.repository.activation(activation_id, for_update=True)
        if activation is None:
            raise NetworkDomainActivationError(
                "activation_not_found",
                "Network-domain activation was not found",
                activation_id=activation_id,
            )
        config_row = await self.repository.get(for_update=True)
        try:
            current_target_ip = self._activation_target_ip()
        except NetworkDomainActivationError:
            current_target_ip = None
        if (
            config_row is None
            or config_row.desired_domain != activation.domain
            or config_row.revision != activation.config_revision
            or config_row.dns_provider != "cloudflare"
            or not config_row.dns_credential_ciphertext
            or not config_row.dns_credential_zone
            or current_target_ip != activation.target_ip
        ):
            raise NetworkDomainActivationError(
                "configuration_changed",
                "Network-domain desired state changed during activation",
                activation_id=activation_id,
            )
        return activation, config_row

    async def _begin_activation_attempt(self, activation_id: str) -> None:
        activation, config_row = await self._locked_activation_context(activation_id)
        now = datetime.utcnow()
        if (
            activation.state == "running"
            and activation.updated_at
            > now - timedelta(seconds=self.ACTIVATION_LEASE_SECONDS)
        ):
            raise NetworkDomainActivationError(
                "activation_in_progress",
                "Network-domain activation is already running",
                activation_id=activation_id,
            )
        if activation.state == "completed":
            raise NetworkDomainActivationError(
                "activation_already_completed",
                "Network-domain activation is already complete",
                activation_id=activation_id,
            )
        activation.state = "running"
        activation.stage = "pending"
        activation.error_code = None
        activation.evidence_json = "{}"
        activation.attempts += 1
        activation.updated_at = now
        activation.completed_at = None
        config_row.state = NetworkDomainState.DNS_PENDING.value
        config_row.updated_by = activation.actor
        config_row.updated_at = now
        await self.repository.session.flush()
        await self._commit_activation_checkpoint(
            activation_id,
            provider_succeeded=False,
        )

    async def _activation_checkpoint(
        self,
        activation_id: str,
        *,
        stage: str,
        config_state: NetworkDomainState,
        evidence_key: str,
        evidence: dict[str, Any],
    ) -> None:
        activation, config_row = await self._locked_activation_context(activation_id)
        stored_evidence = self._activation_evidence(activation)
        stored_evidence[evidence_key] = evidence
        encoded = json.dumps(stored_evidence, sort_keys=True, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > 4096:
            raise NetworkDomainActivationError(
                "activation_evidence_invalid",
                "Activation evidence exceeded its safety bound",
                activation_id=activation_id,
            )
        now = datetime.utcnow()
        activation.state = "running"
        activation.stage = stage
        activation.error_code = None
        activation.evidence_json = encoded
        activation.updated_at = now
        config_row.state = config_state.value
        config_row.updated_by = activation.actor
        config_row.updated_at = now
        await self.repository.session.flush()
        await self._commit_activation_checkpoint(
            activation_id,
            provider_succeeded=True,
        )

    async def _mark_activation_reconciliation(
        self,
        activation_id: str,
        *,
        error_code: str,
    ) -> None:
        try:
            activation, config_row = await self._locked_activation_context(activation_id)
        except NetworkDomainActivationError as exc:
            if exc.code != "configuration_changed":
                raise
            if self.repository is None:
                raise
            activation = await self.repository.activation(activation_id, for_update=True)
            if activation is None:
                raise
            config_row = None
        now = datetime.utcnow()
        activation.state = "reconciliation_required"
        activation.error_code = error_code
        activation.updated_at = now
        if config_row is not None:
            config_row.state = NetworkDomainState.RECONCILIATION_REQUIRED.value
            config_row.updated_by = activation.actor
            config_row.updated_at = now
        await self.repository.session.flush()
        await self._commit_activation_checkpoint(
            activation_id,
            provider_succeeded=False,
        )

    async def _verify_activation_dns(
        self,
        activation: NetworkDomainActivationORM,
    ) -> dict[str, Any]:
        try:
            row, provider, zone_id, records, address = await self._dns_context()
            ipv6_records = await provider.records(
                zone_id,
                name=row.desired_domain,
                record_type="AAAA",
            )
        except (ValueError, NetworkDomainCredentialConfigurationError, CloudflareDNSProviderError):
            raise NetworkDomainActivationError(
                "dns_readback_unavailable",
                "Cloudflare DNS read-back is unavailable",
                activation_id=activation.activation_id,
            ) from None
        if (
            row.desired_domain != activation.domain
            or row.revision != activation.config_revision
            or address != activation.target_ip
            or len(records) != 1
            or records[0].name.rstrip(".") != activation.domain
            or records[0].record_type != "A"
            or records[0].content != activation.target_ip
            or records[0].proxied is not False
            or ipv6_records
        ):
            raise NetworkDomainActivationError(
                "dns_readback_mismatch",
                "DNS-only A record does not match the approved target",
                activation_id=activation.activation_id,
            )
        return {
            "checked_at": self._checked_at(),
            "record_type": "A",
            "target_ip": activation.target_ip,
            "proxied": False,
            "aaaa_absent": True,
        }

    async def _verify_activation_tls(
        self,
        activation: NetworkDomainActivationORM,
    ) -> dict[str, Any]:
        try:
            ok, _detail = await asyncio.wait_for(
                self._tls_probe(activation.domain, [activation.target_ip]),
                timeout=self.config.preflight_timeout_seconds,
            )
        except (OSError, ssl.SSLError, asyncio.TimeoutError):
            ok = False
        if not ok:
            raise NetworkDomainActivationError(
                "tls_sni_failed",
                "TLS SNI verification failed for the approved target",
                activation_id=activation.activation_id,
            )
        return {
            "checked_at": self._checked_at(),
            "sni": activation.domain,
            "target_ip": activation.target_ip,
            "certificate_verified": True,
        }

    async def _verify_activation_headscale(
        self,
        activation: NetworkDomainActivationORM,
    ) -> dict[str, Any]:
        last_error: NetworkDomainActivationError | None = None
        for attempt in range(1, self.ACTIVATION_HEADSCALE_READBACK_ATTEMPTS + 1):
            try:
                node_count = await asyncio.wait_for(
                    self._headscale_probe(activation.domain),
                    timeout=self.overlay.timeout_seconds,
                )
            except NetworkDomainActivationError as exc:
                if exc.activation_id is None:
                    exc.activation_id = activation.activation_id
                if exc.code not in self._RETRIABLE_HEADSCALE_READBACK_ERRORS:
                    raise
                last_error = exc
            except asyncio.TimeoutError:
                last_error = NetworkDomainActivationError(
                    "headscale_timeout",
                    "Headscale authenticated read-back timed out",
                    activation_id=activation.activation_id,
                )
            except (OSError, ValueError, TypeError):
                last_error = NetworkDomainActivationError(
                    "headscale_readback_failed",
                    "Headscale authenticated read-back failed",
                    activation_id=activation.activation_id,
                )
            else:
                if (
                    isinstance(node_count, bool)
                    or not isinstance(node_count, int)
                    or not 0 <= node_count <= 10_000
                ):
                    raise NetworkDomainActivationError(
                        "headscale_response_invalid",
                        "Headscale returned an invalid node inventory",
                        activation_id=activation.activation_id,
                    )
                return {
                    "checked_at": self._checked_at(),
                    "path": "/api/v1/node",
                    "authenticated": True,
                    "node_count": node_count,
                    "readback_attempts": attempt,
                }

            if attempt < self.ACTIVATION_HEADSCALE_READBACK_ATTEMPTS:
                await asyncio.sleep(self.ACTIVATION_HEADSCALE_RETRY_DELAY_SECONDS)

        if last_error is None:  # pragma: no cover - loop bounds are constant
            raise NetworkDomainActivationError(
                "headscale_readback_failed",
                "Headscale authenticated read-back failed",
                activation_id=activation.activation_id,
            )
        raise last_error

    async def _complete_activation(
        self,
        activation_id: str,
    ) -> NetworkDomainActivationResponse:
        activation, config_row = await self._locked_activation_context(activation_id)
        if activation.stage != "headscale_verified":
            raise NetworkDomainActivationError(
                "activation_sequence_incomplete",
                "Activation checks did not complete in the required order",
                activation_id=activation_id,
            )
        now = datetime.utcnow()
        activation.state = "completed"
        activation.stage = "completed"
        activation.error_code = None
        activation.updated_at = now
        activation.completed_at = now
        config_row.state = NetworkDomainState.ACTIVE.value
        config_row.updated_by = activation.actor
        config_row.updated_at = now
        await self.repository.session.flush()
        await self._commit_activation_checkpoint(
            activation_id,
            provider_succeeded=True,
        )
        refreshed = await self.repository.activation(activation_id)
        response = self._activation_response(refreshed)
        if response is None:
            raise NetworkDomainActivationError(
                "activation_not_found",
                "Network-domain activation was not found",
                activation_id=activation_id,
            )
        return response

    async def _run_activation(self, activation_id: str) -> NetworkDomainActivationResponse:
        await self._begin_activation_attempt(activation_id)
        activation = await self.repository.activation(activation_id)
        if activation is None:
            raise NetworkDomainActivationError(
                "activation_not_found",
                "Network-domain activation was not found",
                activation_id=activation_id,
            )
        try:
            dns_evidence = await self._verify_activation_dns(activation)
            await self._activation_checkpoint(
                activation_id,
                stage="dns_verified",
                config_state=NetworkDomainState.DNS_APPLIED,
                evidence_key="dns",
                evidence=dns_evidence,
            )
            activation = await self.repository.activation(activation_id)
            if activation is None:
                raise NetworkDomainActivationError(
                    "activation_not_found",
                    "Network-domain activation was not found",
                    activation_id=activation_id,
                )
            tls_evidence = await self._verify_activation_tls(activation)
            await self._activation_checkpoint(
                activation_id,
                stage="tls_verified",
                config_state=NetworkDomainState.TLS_READY,
                evidence_key="tls",
                evidence=tls_evidence,
            )
            activation = await self.repository.activation(activation_id)
            if activation is None:
                raise NetworkDomainActivationError(
                    "activation_not_found",
                    "Network-domain activation was not found",
                    activation_id=activation_id,
                )
            headscale_evidence = await self._verify_activation_headscale(activation)
            await self._activation_checkpoint(
                activation_id,
                stage="headscale_verified",
                config_state=NetworkDomainState.HEADSCALE_READY,
                evidence_key="headscale",
                evidence=headscale_evidence,
            )
            return await self._complete_activation(activation_id)
        except NetworkDomainActivationError as exc:
            if exc.code != "database_commit_failed":
                await self._mark_activation_reconciliation(
                    activation_id,
                    error_code=exc.code,
                )
            raise

    async def activate(
        self,
        payload: NetworkDomainActivationApply,
        *,
        actor: str,
        approved_contract: dict[str, Any],
    ) -> NetworkDomainActivationResponse:
        if self.repository is None:
            raise RuntimeError("network domain repository is required")
        domain, current_contract = await self.activation_approval_contract()
        if current_contract != approved_contract:
            raise NetworkDomainActivationError(
                "approval_contract_changed",
                "Network-domain desired state changed after approval",
            )
        config_row = await self.repository.get(for_update=True)
        if (
            config_row is None
            or config_row.desired_domain != domain
            or config_row.revision != current_contract["config_revision"]
        ):
            raise NetworkDomainActivationError(
                "approval_contract_changed",
                "Network-domain desired state changed after approval",
            )
        prior = await self.repository.activation_by_idempotency(payload.idempotency_key)
        if prior is not None:
            if (
                prior.domain != domain
                or prior.config_revision != current_contract["config_revision"]
                or prior.target_ip != current_contract["target_ip"]
            ):
                raise NetworkDomainActivationError(
                    "idempotency_conflict",
                    "Activation idempotency key was reused for another desired state",
                    activation_id=prior.activation_id,
                )
            if prior.state == "completed":
                response = self._activation_response(prior)
                if response is None:
                    raise AssertionError("activation response unexpectedly missing")
                return response
            raise NetworkDomainActivationError(
                "activation_requires_reconciliation",
                "Existing activation must use the reconciliation action",
                activation_id=prior.activation_id,
            )
        else:
            active = await self.repository.active_activation()
            if active is not None:
                raise NetworkDomainActivationError(
                    "activation_in_progress",
                    "Another network-domain activation requires reconciliation",
                    activation_id=active.activation_id,
                )
            now = datetime.utcnow()
            activation = NetworkDomainActivationORM(
                activation_id=f"nda_{uuid4().hex}",
                idempotency_key=payload.idempotency_key,
                domain=domain,
                config_revision=current_contract["config_revision"],
                target_ip=current_contract["target_ip"],
                state="pending",
                stage="pending",
                evidence_json="{}",
                error_code=None,
                actor=actor,
                attempts=0,
                created_at=now,
                updated_at=now,
            )
            self.repository.add(activation)
            config_row.state = NetworkDomainState.DNS_PENDING.value
            config_row.updated_by = actor
            config_row.updated_at = now
            await self.repository.session.flush()
            try:
                # Approval and immutable intent commit before any provider read.
                await self.repository.commit()
            except Exception:
                await self.repository.session.rollback()
                raise NetworkDomainActivationError(
                    "activation_intent_commit_failed",
                    "Activation intent could not be persisted",
                ) from None
        return await self._run_activation(activation.activation_id)

    async def reconcile_activation(
        self,
        activation_id: str,
        *,
        actor: str,
        approved_contract: dict[str, Any],
    ) -> NetworkDomainActivationResponse:
        if self.repository is None:
            raise RuntimeError("network domain repository is required")
        resource_id, current_contract = await self.reconciliation_approval_contract(
            activation_id
        )
        if resource_id != activation_id or current_contract != approved_contract:
            raise NetworkDomainActivationError(
                "approval_contract_changed",
                "Activation reconciliation target changed after approval",
                activation_id=activation_id,
            )
        activation = await self.repository.activation(activation_id)
        if activation is None:
            raise NetworkDomainActivationError(
                "activation_not_found",
                "Network-domain activation was not found",
                activation_id=activation_id,
            )
        if activation.state == "completed":
            response = self._activation_response(activation)
            if response is None:
                raise AssertionError("activation response unexpectedly missing")
            return response
        # The mutation audit records the reconciling actor; the durable row
        # retains the principal who authorized the original activation.
        _ = actor
        return await self._run_activation(activation_id)

    async def dns_mutations(self, limit: int = 20) -> list[NetworkDomainDNSMutationResponse]:
        if self.repository is None:
            raise RuntimeError("network domain repository is required")
        return [
            self._dns_mutation_response(row)
            for row in await self.repository.dns_mutations(limit)
        ]
