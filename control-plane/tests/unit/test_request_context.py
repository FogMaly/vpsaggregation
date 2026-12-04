from __future__ import annotations

import re

import httpx
import pytest

from app.api import create_app


@pytest.mark.asyncio
async def test_safe_request_id_is_preserved_and_returned() -> None:
    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://control.test",
    ) as client:
        response = await client.get(
            "/health",
            headers={"X-Request-ID": "request-20260719-a"},
        )

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "request-20260719-a"


@pytest.mark.asyncio
async def test_untrusted_request_id_is_replaced_with_a_bounded_value() -> None:
    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://control.test",
    ) as client:
        response = await client.get(
            "/health",
            headers={"X-Request-ID": "bad value with spaces"},
        )

    request_id = response.headers["X-Request-ID"]
    assert re.fullmatch(r"req_[0-9a-f]{32}", request_id)
