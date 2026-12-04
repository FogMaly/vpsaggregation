"""HTTP error responses that never echo request input values."""
from __future__ import annotations

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


async def redacted_request_validation_exception_handler(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    """Preserve validation locations/messages while removing submitted values."""
    errors = []
    for raw_error in exc.errors():
        error = dict(raw_error)
        error.pop("input", None)
        errors.append(error)
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})
