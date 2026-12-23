"""Error type and handlers. Every non-2xx response has the shape
{"error": {"code", "message", "hint"?, "details"?}} (docs/API.md §Errors)."""
from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("portal_api")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, hint: str | None = None, details: Any = None):
        super().__init__(message)
        self.status, self.code, self.message, self.hint, self.details = status, code, message, hint, details

    def body(self) -> dict:
        err: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.hint:
            err["hint"] = self.hint
        if self.details is not None:
            err["details"] = self.details
        return {"error": err}


def not_found(what: str) -> ApiError:
    return ApiError(404, "NOT_FOUND", f"{what} not found.")


def install_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return JSONResponse(status_code=exc.status, content=exc.body())

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        # Report field locations only; never echo submitted values (they may contain passwords).
        fields = sorted({".".join(str(p) for p in e.get("loc", ())[1:]) or "body" for e in exc.errors()})
        return JSONResponse(
            status_code=422,
            content=ApiError(422, "VALIDATION_FAILED", "The request is incomplete or malformed.",
                             f"Check these fields: {', '.join(fields)}.").body(),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException):
        code = "NOT_FOUND" if exc.status_code == 404 else f"HTTP_{exc.status_code}"
        return JSONResponse(status_code=exc.status_code, content=ApiError(exc.status_code, code, str(exc.detail)).body())

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception):
        log.exception("Unhandled error")
        return JSONResponse(
            status_code=500,
            content=ApiError(500, "INTERNAL_ERROR", "The portal API hit an unexpected error.",
                             "See the API console / logs/portal_api.log for the stack trace.").body(),
        )
