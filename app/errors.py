from __future__ import annotations

from fastapi import HTTPException
from fastapi.responses import JSONResponse


def anthropic_error(status_code: int, error_type: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"type": "error", "error": {"type": error_type, "message": message}},
    )


def http_exception_handler(_: object, exc: HTTPException) -> JSONResponse:
    if isinstance(exc.detail, dict) and exc.detail.get("type") == "error":
        return JSONResponse(status_code=exc.status_code, content=exc.detail)
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "type": "error",
            "error": {"type": "api_error", "message": str(exc.detail)},
        },
    )

