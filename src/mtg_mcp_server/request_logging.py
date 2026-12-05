"""Per-call request logging: who called which tool, how long it took, and how it ended.

``CallerLoggingMiddleware`` binds the caller's email, a short request ID and the
tool name into structlog's context for the duration of each tool call. Every log
line emitted during the call (workflow events, ``http_error`` from upstream
services, bulk-data loading) then carries the same fields, so one Cloud Logging
query such as ``jsonPayload.email="someone@example.com"`` shows everything that
caller did.
"""

from __future__ import annotations

import time
import uuid
from typing import TYPE_CHECKING, Any

import structlog
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware

if TYPE_CHECKING:
    from fastmcp.server.middleware.middleware import CallNext, MiddlewareContext

log = structlog.get_logger(service="requests")

ANONYMOUS = "anonymous"


def caller_email() -> str:
    """Return the verified caller's email (lowercase), or ``"anonymous"``.

    Without Google sign-in (stdio, or HTTP with auth off) there is no token.
    """
    try:
        token = get_access_token()
    except Exception:  # pragma: no cover - defensive: never break a call over logging
        return ANONYMOUS
    if token is None:
        return ANONYMOUS
    email = (getattr(token, "claims", None) or {}).get("email")
    return str(email).lower() if email else ANONYMOUS


def _elapsed_ms(start: float) -> float:
    return round((time.monotonic() - start) * 1000, 1)


class CallerLoggingMiddleware(Middleware):
    """Log ``tool_call.start`` and ``tool_call`` for every tool call, tagged with the caller."""

    async def on_call_tool(
        self, context: MiddlewareContext[Any], call_next: CallNext[Any, Any]
    ) -> Any:
        tool = str(getattr(context.message, "name", "unknown"))
        request_id = uuid.uuid4().hex[:8]
        start = time.monotonic()
        with structlog.contextvars.bound_contextvars(
            email=caller_email(), request_id=request_id, tool=tool
        ):
            log.info("tool_call.start")
            try:
                result = await call_next(context)
            except BaseException as exc:
                # Includes CancelledError, e.g. when Cloud Run cuts a call at its timeout.
                log.warning(
                    "tool_call",
                    outcome=type(exc).__name__,
                    error=str(exc)[:300],
                    duration_ms=_elapsed_ms(start),
                )
                raise
            log.info("tool_call", outcome="ok", duration_ms=_elapsed_ms(start))
            return result
