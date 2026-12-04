"""Bounded request correlation shared by responses and logs."""
from __future__ import annotations

import contextvars
import re
from uuid import uuid4


REQUEST_ID_HEADER = b"x-request-id"
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{7,127}$")
_request_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "vpsaggregation_request_id",
    default="unbound",
)


def current_request_id() -> str:
    return _request_id.get()


def bind_request_id(request_id: str) -> contextvars.Token:
    """Bind a validated correlation ID for non-HTTP jobs and return its token."""
    if not REQUEST_ID_PATTERN.fullmatch(request_id):
        raise ValueError("request_id is invalid")
    return _request_id.set(request_id)


def reset_request_id(token: contextvars.Token) -> None:
    _request_id.reset(token)


def _request_id_from_scope(scope: dict) -> str:
    for name, value in scope.get("headers", []):
        if name.lower() != REQUEST_ID_HEADER:
            continue
        try:
            candidate = value.decode("ascii")
        except UnicodeDecodeError:
            break
        if REQUEST_ID_PATTERN.fullmatch(candidate):
            return candidate
        break
    return f"req_{uuid4().hex}"


class RequestContextMiddleware:
    """Attach one safe correlation ID without trusting arbitrary header text."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        request_id = _request_id_from_scope(scope)
        scope.setdefault("state", {})["request_id"] = request_id
        token = _request_id.set(request_id)

        async def send_with_request_id(message) -> None:
            if message.get("type") == "http.response.start":
                headers = [
                    (name, value)
                    for name, value in message.get("headers", [])
                    if name.lower() != REQUEST_ID_HEADER
                ]
                headers.append((REQUEST_ID_HEADER, request_id.encode("ascii")))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            _request_id.reset(token)
