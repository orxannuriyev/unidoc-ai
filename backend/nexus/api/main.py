"""FastAPI application: ``uvicorn nexus.api.main:app``.

* every route lives under ``/api`` (see API.md);
* CORS for the Next.js dev server (http://localhost:3000);
* structured JSON logs with a request id per request (``X-Request-ID`` in and out);
* request body limits enforced while streaming (uploads: ``settings.upload_max_mb``; everything else
  ``MAX_JSON_BYTES``), so oversized or chunked bodies are cut off before they are buffered;
* every error is ``{"error": {code, message, detail, request_id}}``.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
import sys
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from nexus.core.config import Settings, get_settings
from nexus.storage.uploads import UploadRejected
from nexus.storage.warehouse import NoWarehouseError

from .deps import AppState
from .errors import ApiError, error_body

API_PREFIX = "/api"
API_VERSION = "1.0"
MAX_JSON_BYTES = 2 * 1024 * 1024
UPLOAD_PATHS = ("/api/sources/upload",)
CORS_ORIGINS = [f"http://{h}:{p}" for h in ("localhost", "127.0.0.1") for p in (3000, 3001)]
_RID_RE = re.compile(r"^[A-Za-z0-9_\-]{8,64}$")

request_id_var: ContextVar[str | None] = ContextVar("nexus_request_id", default=None)


# ============================================================================ logging
class JsonFormatter(logging.Formatter):
    _STD = set(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime"}

    def format(self, record: logging.LogRecord) -> str:
        d: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": record.levelname.lower(), "logger": record.name, "msg": record.getMessage(),
        }
        rid = request_id_var.get()
        if rid:
            d["request_id"] = rid
        for k, v in record.__dict__.items():
            if k not in self._STD and not k.startswith("_"):
                d[k] = v
        if record.exc_info:
            d["exc"] = self.formatException(record.exc_info)[-2000:]
        return json.dumps(d, ensure_ascii=False, default=str)


def configure_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger("nexus")
    if any(getattr(h, "_nexus_json", False) for h in root.handlers):
        return
    h = logging.StreamHandler(sys.stderr)
    h.setFormatter(JsonFormatter())
    h._nexus_json = True  # type: ignore[attr-defined]
    root.addHandler(h)
    root.setLevel(level)
    root.propagate = False


log = logging.getLogger("nexus.api")


# ============================================================================ responses
def _clean(o: Any) -> Any:
    if isinstance(o, float):
        return None if (math.isnan(o) or math.isinf(o)) else o
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    return o


class SafeJSONResponse(JSONResponse):
    """JSON response that turns NaN/Infinity into null instead of failing."""

    def render(self, content: Any) -> bytes:
        try:
            return json.dumps(content, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        except (ValueError, TypeError):
            from fastapi.encoders import jsonable_encoder

            return json.dumps(_clean(jsonable_encoder(content)), ensure_ascii=False, allow_nan=False,
                              separators=(",", ":"), default=str).encode("utf-8")


def _err(status: int, code: str, message: str, detail: Any = None, headers: dict[str, str] | None = None) -> JSONResponse:
    return SafeJSONResponse(error_body(code, message, detail, request_id_var.get()), status_code=status, headers=headers)


# ============================================================================ middleware (pure ASGI)
class BodyLimitExceeded(StarletteHTTPException):
    """Raised from ``receive`` when the body grows past the limit (FastAPI re-raises HTTP exceptions
    from body parsing unchanged, so this becomes a 413 envelope instead of a generic 400)."""

    def __init__(self, limit: int):
        super().__init__(413, f"request body exceeds the {limit // (1024 * 1024)} MB limit")


class RequestContextMiddleware:
    """Request id, access log and streaming body-size limit."""

    def __init__(self, app: ASGIApp, upload_limit: int, json_limit: int = MAX_JSON_BYTES):
        self.app = app
        self.upload_limit = upload_limit
        self.json_limit = json_limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        rid = headers.get("x-request-id", "")
        if not _RID_RE.match(rid):
            rid = secrets.token_hex(8)
        token = request_id_var.set(rid)
        path = scope.get("path", "")
        limit = self.upload_limit if path in UPLOAD_PATHS else self.json_limit
        t0 = time.perf_counter()
        status_holder = {"status": 500}
        started = {"v": False}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                started["v"] = True
                status_holder["status"] = message["status"]
                hdrs = list(message.get("headers", []))
                hdrs.append((b"x-request-id", rid.encode()))
                message = {**message, "headers": hdrs}
            await send(message)

        try:
            cl = headers.get("content-length")
            if cl is not None and cl.isdigit() and int(cl) > limit:
                resp = _err(413, "payload_too_large", f"request body exceeds the {limit // (1024 * 1024)} MB limit",
                            detail={"limit_bytes": limit})
                await resp(scope, receive, send_wrapper)
                return
            received = {"n": 0}

            async def limited_receive() -> Message:
                msg = await receive()
                if msg["type"] == "http.request":
                    received["n"] += len(msg.get("body", b""))
                    if received["n"] > limit:
                        raise BodyLimitExceeded(limit)
                return msg

            try:
                await self.app(scope, limited_receive, send_wrapper)
            except BodyLimitExceeded:
                if not started["v"]:
                    resp = _err(413, "payload_too_large",
                                f"request body exceeds the {limit // (1024 * 1024)} MB limit", detail={"limit_bytes": limit})
                    await resp(scope, receive, send_wrapper)
        finally:
            ms = round((time.perf_counter() - t0) * 1000, 1)
            log.info("request", extra={"method": scope.get("method"), "path": path,
                                       "status": status_holder["status"], "duration_ms": ms})
            request_id_var.reset(token)


# ============================================================================ app factory
def _warm(state: AppState) -> None:
    try:
        from .routers.overview import cached_overview

        ctx = state.context(required=False)
        if ctx is not None:
            ov = cached_overview(state, ctx)
            log.info("overview cache warmed", extra={"warehouse_version": ctx.version})
            from nexus.analytics.proactive import discover

            state.cache.get_or_compute(("findings", ctx.version), lambda: discover(ctx, ov))
            log.info("proactive findings warmed", extra={"warehouse_version": ctx.version})
    except Exception as e:  # noqa: BLE001 - best effort
        log.info("overview warm-up skipped", extra={"error": repr(e)})


def create_app(settings: Settings | None = None) -> FastAPI:
    configure_logging()
    s = settings or get_settings()
    state = AppState(s)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # warm the Command Center cache for the current version in the background (server start only)
        if os.environ.get("NEXUS_API_WARM", "1") != "0":
            threading.Thread(target=_warm, args=(state,), name="nexus-warm", daemon=True).start()
        yield

    app = FastAPI(title="UniDocAI API", version=API_VERSION, default_response_class=SafeJSONResponse,
                  docs_url=f"{API_PREFIX}/docs", openapi_url=f"{API_PREFIX}/openapi.json", redoc_url=None,
                  lifespan=lifespan)
    app.state.nexus = state

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, e: ApiError) -> JSONResponse:
        return _err(e.status, e.code, e.message, e.detail, e.headers)

    @app.exception_handler(UploadRejected)
    async def _upload_rejected(_: Request, e: UploadRejected) -> JSONResponse:
        msg = str(e)
        status = 413 if "exceeds" in msg else 415 if "not allowed" in msg else 400
        return _err(status, "upload_rejected", msg)

    @app.exception_handler(NoWarehouseError)
    async def _no_wh(_: Request, e: NoWarehouseError) -> JSONResponse:
        return _err(409, "no_warehouse", str(e))

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, e: RequestValidationError) -> JSONResponse:
        errs = [{"loc": list(x.get("loc", [])), "msg": x.get("msg"), "type": x.get("type")} for x in e.errors()[:20]]
        return _err(422, "invalid_request", "request validation failed", detail=errs)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, e: StarletteHTTPException) -> JSONResponse:
        code = {404: "not_found", 405: "method_not_allowed", 413: "payload_too_large"}.get(e.status_code, "http_error")
        return _err(e.status_code, code, str(e.detail), headers=getattr(e, "headers", None))

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, e: Exception) -> JSONResponse:
        log.exception("unhandled error", extra={"error_type": type(e).__name__})
        return _err(500, "internal_error", "internal server error (see the server log for this request id)",
                    detail={"type": type(e).__name__})

    from .routers import analytics, connectors, copilot, datahub, evidence, graph, memory, overview, public_api, reports, system

    for r in (system.router, datahub.router, overview.router, copilot.router, graph.router, evidence.router,
              analytics.router, reports.router, memory.router, connectors.router, public_api.router):
        app.include_router(r, prefix=API_PREFIX)

    # Public demo: visitors coming through a tunnel (host is not localhost) may only read and ask questions.
    # Uploads, deletes, rebuilds, connectors, API keys, rules and memory edits stay local-only; AI mode is
    # switched to Standard so public traffic never spends LLM credits. Enabled with NEXUS_PUBLIC_DEMO=1.
    import os as _os

    if _os.environ.get("NEXUS_PUBLIC_DEMO") == "1":
        _ALLOWED_POST = ("/api/copilot/ask", "/api/copilot/ask/stream", "/api/copilot/stream")

        @app.middleware("http")
        async def _public_guard(request: Request, call_next):  # type: ignore[no-untyped-def]
            host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(":")[0].lower()
            public = host not in ("localhost", "127.0.0.1", "::1", "")
            if public:
                path = request.url.path
                # open to everyone, except what could reach this computer / network (connectors), mint API keys,
                # or destroy the shared demo data (permanent delete; "exclude from data" stays available)
                blocked = (path.startswith(f"{API_PREFIX}/connectors") or path.startswith(f"{API_PREFIX}/integration")
                           or (request.method == "DELETE" and path.startswith(f"{API_PREFIX}/sources/")))
                if blocked:
                    return _err(403, "public_demo_read_only", "Not available in the public demo (system connections, API keys and permanent delete are admin-only).")
                request.scope.setdefault("state", {})["public_demo"] = True
            return await call_next(request)

    # request id + streaming body limit (+1 MB allowance for multipart framing)
    app.add_middleware(RequestContextMiddleware, upload_limit=int(s.upload_max_mb) * 1024 * 1024 + 1024 * 1024)
    # outermost, so every response (including 413s from the limit) carries CORS headers
    app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_credentials=False,
                       allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
                       allow_headers=["Content-Type", "X-Request-ID", "X-User", "Accept", "Last-Event-ID", "Authorization", "X-API-Key"],
                       expose_headers=["X-Request-ID", "Content-Disposition", "Location"])
    return app


app = create_app()
