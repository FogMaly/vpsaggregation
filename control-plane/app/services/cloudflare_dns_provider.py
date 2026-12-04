"""Narrow Cloudflare DNS-only provider used by durable domain mutations."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx


class CloudflareDNSProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class CloudflareDNSRecord:
    record_id: str
    name: str
    record_type: str
    content: str
    proxied: bool
    ttl: int


class CloudflareDNSProvider:
    API = "https://api.cloudflare.com/client/v4"

    def __init__(self, token: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.token = token
        self.transport = transport

    async def _request(self, method: str, path: str, **kwargs) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        try:
            async with httpx.AsyncClient(
                base_url=self.API,
                headers=headers,
                timeout=8.0,
                trust_env=False,
                transport=self.transport,
            ) as client:
                response = await client.request(method, path, **kwargs)
        except httpx.HTTPError:
            raise CloudflareDNSProviderError("Cloudflare DNS API is unavailable") from None
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code >= 400 or body.get("success") is not True:
            raise CloudflareDNSProviderError("Cloudflare rejected the DNS operation")
        return body

    async def zone_id(self, zone: str) -> str:
        body = await self._request("GET", "/zones", params={"name": zone, "per_page": 2})
        rows = body.get("result")
        if not isinstance(rows, list) or len(rows) != 1 or not rows[0].get("id"):
            raise CloudflareDNSProviderError("Cloudflare zone read-back is ambiguous")
        return str(rows[0]["id"])

    @staticmethod
    def _record(value: dict[str, Any]) -> CloudflareDNSRecord:
        record_id = value.get("id")
        name = value.get("name")
        record_type = value.get("type")
        content = value.get("content")
        proxied = value.get("proxied")
        ttl = value.get("ttl", 1)
        if (
            not isinstance(record_id, str)
            or not record_id
            or not isinstance(name, str)
            or not name
            or not isinstance(record_type, str)
            or not record_type
            or not isinstance(content, str)
            or not content
            or not isinstance(proxied, bool)
            or isinstance(ttl, bool)
            or not isinstance(ttl, int)
            or ttl < 1
        ):
            raise CloudflareDNSProviderError("Cloudflare DNS record is invalid")
        return CloudflareDNSRecord(
            record_id=record_id,
            name=name.lower(),
            record_type=record_type.upper(),
            content=content,
            proxied=proxied,
            ttl=ttl,
        )

    async def records(self, zone_id: str, *, name: str, record_type: str) -> list[CloudflareDNSRecord]:
        body = await self._request(
            "GET",
            f"/zones/{zone_id}/dns_records",
            params={"name": name, "type": record_type, "per_page": 100},
        )
        rows = body.get("result")
        if not isinstance(rows, list) or len(rows) > 10:
            raise CloudflareDNSProviderError("Cloudflare DNS read-back is invalid")
        return [self._record(row) for row in rows if isinstance(row, dict)]

    async def upsert_dns_only_a(
        self,
        zone_id: str,
        *,
        name: str,
        address: str,
        existing: list[CloudflareDNSRecord],
    ) -> CloudflareDNSRecord:
        if len(existing) > 1:
            raise CloudflareDNSProviderError("Multiple A records require manual reconciliation")
        payload = {
            "type": "A",
            "name": name,
            "content": address,
            "ttl": 1,
            "proxied": False,
            "comment": "Managed by VPSAggregation",
        }
        if existing:
            body = await self._request(
                "PUT",
                f"/zones/{zone_id}/dns_records/{existing[0].record_id}",
                json=payload,
            )
        else:
            body = await self._request("POST", f"/zones/{zone_id}/dns_records", json=payload)
        result = body.get("result")
        if not isinstance(result, dict):
            raise CloudflareDNSProviderError("Cloudflare DNS write response is invalid")
        return self._record(result)
