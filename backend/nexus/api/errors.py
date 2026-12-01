"""Uniform API errors: every failure is returned as ``{"error": {code, message, detail, request_id}}``."""
from __future__ import annotations

from typing import Any


class ApiError(Exception):
    """Raise from routers / services to return a structured error with an HTTP status."""

    def __init__(self, status: int, code: str, message: str, detail: Any = None, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.detail = detail
        self.headers = headers


def error_body(code: str, message: str, detail: Any = None, request_id: str | None = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "detail": detail, "request_id": request_id}}


def not_found(what: str, ident: Any) -> ApiError:
    return ApiError(404, "not_found", f"{what} {ident!r} not found")


def no_warehouse() -> ApiError:
    return ApiError(409, "no_warehouse", "no published warehouse version yet: register sources and run a build "
                    "(POST /api/sources/demo, then POST /api/build)")
