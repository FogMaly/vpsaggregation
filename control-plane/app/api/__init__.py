"""
FastAPI application setup and routing.
"""
from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes import (
    agent_api,
    agent_distribution,
    auth,
    data_plane,
    decisions,
    desktop,
    distributions,
    files,
    ingress,
    install,
    komari,
    network,
    network_domain,
    network_probes,
    nodes,
    overlay,
    remote_exec,
    resource_pools,
    storage_connectors,
    strategies,
    transfers,
)
from app.core.auth import ADMIN_BROWSER_COOKIE_NAME
from app.core.config import LOCAL_ENVIRONMENTS, settings
from app.core.http_errors import redacted_request_validation_exception_handler
from app.core.release import release_metadata
from app.core.request_context import RequestContextMiddleware
from app.services.data_plane_status_service import DataPlaneStatusError
from app.services.health_service import HealthService


_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_SECURITY_RESPONSE_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
)


def _header_value(headers: list[tuple[bytes, bytes]], target: bytes) -> str | None:
    for name, value in headers:
        if name.lower() == target:
            try:
                return value.decode("latin-1").strip()
            except Exception:
                return None
    return None


def _normalize_origin_parts(scheme: str, netloc: str) -> str:
    clean_scheme = scheme.split(",", 1)[0].strip().lower()
    clean_netloc = netloc.strip().lower()
    if clean_scheme == "https" and clean_netloc.endswith(":443"):
        clean_netloc = clean_netloc[:-4]
    elif clean_scheme == "http" and clean_netloc.endswith(":80"):
        clean_netloc = clean_netloc[:-3]
    return f"{clean_scheme}://{clean_netloc}"


def _origin_matches_request(origin: str, *, scheme: str, host: str, allowed_origins: list[str]) -> bool:
    parsed = urlsplit(origin.strip())
    if not parsed.scheme or not parsed.netloc:
        return False
    normalized_origin = _normalize_origin_parts(parsed.scheme, parsed.netloc)
    expected_origin = _normalize_origin_parts(scheme, host)
    if normalized_origin == expected_origin:
        return True
    for candidate in allowed_origins:
        cleaned = candidate.strip().rstrip("/")
        if not cleaned or cleaned == "*":
            continue
        parsed_candidate = urlsplit(cleaned)
        if parsed_candidate.scheme and parsed_candidate.netloc:
            if normalized_origin == _normalize_origin_parts(
                parsed_candidate.scheme, parsed_candidate.netloc
            ):
                return True
        elif normalized_origin == cleaned.lower():
            return True
    return False


class SecurityHardeningMiddleware:
    """Defense-in-depth security headers + browser cookie CSRF/Origin enforcement."""

    def __init__(self, app, *, allowed_origins: list[str]) -> None:
        self.app = app
        self.allowed_origins = allowed_origins

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        headers: list[tuple[bytes, bytes]] = list(scope.get("headers") or [])

        if method in _STATE_CHANGING_METHODS:
            cookie_header = _header_value(headers, b"cookie") or ""
            has_admin_cookie = f"{ADMIN_BROWSER_COOKIE_NAME}=" in cookie_header
            has_non_cookie_auth = bool(
                _header_value(headers, b"authorization")
                or _header_value(headers, settings.api.api_key_header.lower().encode("ascii"))
                or _header_value(headers, settings.api.node_token_header.lower().encode("ascii"))
            )
            if has_admin_cookie and not has_non_cookie_auth:
                sec_fetch_site = (_header_value(headers, b"sec-fetch-site") or "").lower()
                if sec_fetch_site == "cross-site":
                    resp = JSONResponse(
                        status_code=403,
                        content={"detail": "Cross-site request blocked"},
                    )
                    await resp(scope, receive, send)
                    return

                host = _header_value(headers, b"host") or ""
                raw_proto = (
                    _header_value(headers, b"x-forwarded-proto")
                    or str(scope.get("scheme") or "http")
                )
                proto = raw_proto.split(",", 1)[0].strip().lower()
                origin = _header_value(headers, b"origin")
                referer = _header_value(headers, b"referer")

                if origin and host:
                    if not _origin_matches_request(
                        origin,
                        scheme=proto,
                        host=host,
                        allowed_origins=self.allowed_origins,
                    ):
                        resp = JSONResponse(
                            status_code=403,
                            content={"detail": "Browser session origin denied"},
                        )
                        await resp(scope, receive, send)
                        return
                elif referer and host:
                    if not _origin_matches_request(
                        referer,
                        scheme=proto,
                        host=host,
                        allowed_origins=self.allowed_origins,
                    ):
                        resp = JSONResponse(
                            status_code=403,
                            content={"detail": "Browser session referer denied"},
                        )
                        await resp(scope, receive, send)
                        return

        async def send_with_security_headers(message) -> None:
            if message.get("type") == "http.response.start":
                raw_headers = list(message.get("headers") or [])
                existing_names = {name.lower() for name, _ in raw_headers}
                for header_name, header_value in _SECURITY_RESPONSE_HEADERS:
                    if header_name not in existing_names:
                        raw_headers.append((header_name, header_value))
                message["headers"] = raw_headers
            await send(message)

        await self.app(scope, receive, send_with_security_headers)


def create_app() -> FastAPI:
    """Create and configure FastAPI application."""
    is_local = settings.environment.strip().lower() in LOCAL_ENVIRONMENTS
    expose_docs = is_local or settings.debug

    app = FastAPI(
        title=settings.app_name,
        version=settings.version,
        debug=settings.debug,
        docs_url="/docs" if expose_docs else None,
        redoc_url="/redoc" if expose_docs else None,
        openapi_url="/openapi.json" if expose_docs else None,
    )
    app.add_exception_handler(
        RequestValidationError,
        redacted_request_validation_exception_handler,
    )

    @app.exception_handler(DataPlaneStatusError)
    async def data_plane_status_error_handler(_request, _exc: DataPlaneStatusError):
        return JSONResponse(
            status_code=503,
            content={"detail": "data-plane is not currently eligible"},
        )

    app.add_middleware(RequestContextMiddleware)

    cors_origins = list(settings.api.cors_origins)
    # Never combine wildcard CORS with allow_credentials=True (prevents cross-origin credential reflection)
    allow_credentials = bool(cors_origins) and "*" not in cors_origins

    app.add_middleware(
        SecurityHardeningMiddleware,
        allowed_origins=cors_origins,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=allow_credentials,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Node-Token", "X-Request-ID"],
    )

    # Core routers (enterprise IAM, SCIM, security_audit, agent_v2, device_enrollments stripped)
    app.include_router(agent_api.router)
    app.include_router(auth.router)
    app.include_router(auth.router, prefix="/api")
    app.include_router(nodes.router)
    app.include_router(nodes.router, prefix="/api")
    app.include_router(data_plane.router, prefix="/api")
    app.include_router(network.router, prefix="/api")
    app.include_router(network_domain.router, prefix="/api")
    app.include_router(network_probes.router, prefix="/api")
    app.include_router(remote_exec.router)
    app.include_router(remote_exec.router, prefix="/api")
    app.include_router(komari.router)
    app.include_router(komari.router, prefix="/api")
    app.include_router(files.router)
    app.include_router(files.router, prefix="/api")
    app.include_router(files.providers_router)
    app.include_router(files.providers_router, prefix="/api")
    app.include_router(transfers.router)
    app.include_router(transfers.router, prefix="/api")
    app.include_router(desktop.router, prefix="/api")
    app.include_router(distributions.router, prefix="/api")
    app.include_router(strategies.router)
    app.include_router(strategies.router, prefix="/api")
    app.include_router(resource_pools.router)
    app.include_router(resource_pools.router, prefix="/api")
    app.include_router(resource_pools.capabilities_router)
    app.include_router(resource_pools.capabilities_router, prefix="/api")
    app.include_router(storage_connectors.router)
    app.include_router(storage_connectors.router, prefix="/api")
    app.include_router(overlay.router, prefix="/api")
    app.include_router(decisions.router)
    app.include_router(decisions.router, prefix="/api")
    app.include_router(ingress.router)
    app.include_router(ingress.router, prefix="/api")
    app.include_router(install.router)
    app.include_router(agent_distribution.router)

    @app.get("/health")
    async def health_check():
        return {"status": "healthy", "release": release_metadata()}

    @app.get("/ready")
    @app.get("/health/ready", include_in_schema=False)
    async def readiness_check():
        service = getattr(app.state, "health_service", None)
        if service is None:
            manager = getattr(app.state, "worker_manager", None)
            service = HealthService(
                worker_status_provider=manager.status if manager is not None else None,
            )
        ready, report = await service.readiness()
        report["release"] = release_metadata()
        return JSONResponse(status_code=200 if ready else 503, content=report)

    return app
