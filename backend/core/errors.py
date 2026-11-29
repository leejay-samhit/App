"""Standard error responses, request ids and sanitised error logging (Nov 2026).

Every response carries `X-Request-ID`. Every error response keeps FastAPI's
`detail` (older app builds read it) and adds one envelope:

    {"success": false, "detail": ..., "error": {"code": "...", "message": "...", "request_id": "..."}}

Unhandled exceptions never leak a stack trace, file path or database message
to the client: they become a 500 (or 503 when the database is briefly
unreachable) with a plain sentence, while the full, sanitised details go to the
server log and the admin-only `error_logs` collection (passwords, OTPs, tokens
and keys are never recorded — only method, path, status, timing and the
exception type / short message with secrets masked).
"""
from __future__ import annotations

import contextvars
import logging
import re
import time
import traceback
import uuid
from typing import Any, Dict

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from core.batch_jobs import is_transient
from core.db import db

log = logging.getLogger("errors")
request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")

CODES = {400: "BAD_REQUEST", 401: "UNAUTHORIZED", 403: "FORBIDDEN", 404: "RESOURCE_NOT_FOUND", 405: "METHOD_NOT_ALLOWED",
         408: "REQUEST_TIMEOUT", 409: "CONFLICT", 413: "PAYLOAD_TOO_LARGE", 415: "UNSUPPORTED_MEDIA_TYPE",
         422: "VALIDATION_ERROR", 429: "TOO_MANY_REQUESTS", 500: "INTERNAL_ERROR", 502: "BAD_GATEWAY",
         503: "SERVICE_UNAVAILABLE", 504: "GATEWAY_TIMEOUT"}
MESSAGES = {400: "Please check your information and try again.", 401: "Your session has expired. Please sign in again.",
            403: "You don't have permission to perform this action.", 404: "The requested information could not be found.",
            405: "This action isn't available.", 409: "This information has changed. Please refresh and try again.",
            413: "This file is too large. Please select a smaller file.", 415: "This file type isn't supported.",
            422: "Some information is missing or incorrect.", 429: "Too many attempts. Please wait before trying again.",
            500: "Something went wrong. Please try again shortly.", 503: "Service temporarily unavailable. Please try again shortly."}
_SECRET = re.compile(r"(?i)(password|passwd|otp|token|secret|api[_-]?key|authorization|pin|private_key)(['\"]?\s*[:=]\s*)(['\"]?)[^\s,'\"}&]+")
_URI = re.compile(r"mongodb(\+srv)?://[^\s]+")
_PATHS = ("/payments", "/wallet", "/razorpay", "/withdraw", "/payout", "/topup", "/refund")


def _mask(s: str) -> str:
    return _URI.sub("mongodb://***", _SECRET.sub(r"\1\2\3***", s or ""))[:500]


def category_for(path: str, status: int, exc: BaseException | None = None) -> str:
    if exc is not None and type(exc).__module__.startswith(("pymongo", "motor", "bson")):
        return "database"
    if status in (401, 403):
        return "authentication"
    if any(p in path for p in _PATHS):
        return "payment"
    if "/img" in path or "image" in path or "upload" in path or status in (413, 415):
        return "image_file"
    return "api"


def envelope(status: int, detail: Any, message: str | None = None) -> Dict[str, Any]:
    msg = message or (detail if isinstance(detail, str) else (detail.get("message") if isinstance(detail, dict) and isinstance(detail.get("message"), str) else None)) \
        or MESSAGES.get(status) or MESSAGES[500 if status >= 500 else 400]
    return {"success": False, "detail": detail, "error": {"code": CODES.get(status, f"HTTP_{status}"), "message": msg,
                                                          "request_id": request_id_var.get()}}


async def record(request: Request, status: int, duration_ms: float, exc: BaseException | None = None, note: str = "") -> None:
    try:
        await db.error_logs.insert_one({
            "request_id": request_id_var.get(), "at": time.time(), "method": request.method, "path": request.url.path[:200],
            "status": status, "duration_ms": round(duration_ms, 1), "category": category_for(request.url.path, status, exc),
            "severity": "critical" if status >= 500 else "warning",
            "error_type": type(exc).__name__ if exc else None, "message": _mask(str(exc) if exc else note),
        })
    except Exception:  # noqa: BLE001 — logging must never break the request
        pass


def install(app: FastAPI) -> None:
    @app.middleware("http")
    async def _request_id(request: Request, call_next):
        rid = (request.headers.get("x-request-id") or "")[:64]
        if not re.fullmatch(r"[A-Za-z0-9._-]{8,64}", rid):
            rid = uuid.uuid4().hex
        request_id_var.set(rid)
        t0 = time.perf_counter()
        response = await call_next(request)
        response.headers["X-Request-ID"] = rid
        ms = (time.perf_counter() - t0) * 1000
        if response.status_code >= 500 and not getattr(request.state, "error_logged", False):
            await record(request, response.status_code, ms, note="server error response")
        return response

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        if exc.status_code >= 500:
            request.state.error_logged = True
            await record(request, exc.status_code, 0, note=str(exc.detail))
        return JSONResponse(envelope(exc.status_code, exc.detail), status_code=exc.status_code, headers=getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        # Field names only — never echo the submitted values back.
        errs = [{"loc": list(e.get("loc", [])), "msg": e.get("msg"), "type": e.get("type")} for e in exc.errors()][:20]
        fields = sorted({str(e["loc"][-1]) for e in errs if e["loc"]})
        msg = "Some information is missing or incorrect" + (f": {', '.join(fields[:5]).replace('_', ' ')}." if fields else ".")
        return JSONResponse(envelope(422, errs, msg), status_code=422)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        status = 503 if is_transient(exc) else 500
        log.error("unhandled %s %s [%s]: %s\n%s", request.method, request.url.path, request_id_var.get(),
                  type(exc).__name__, _mask("".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-3000:]))
        request.state.error_logged = True
        await record(request, status, 0, exc)
        return JSONResponse(envelope(status, MESSAGES[status]), status_code=status,
                            headers={"X-Request-ID": request_id_var.get()})
