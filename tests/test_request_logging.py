"""Tests for per-call caller logging."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import structlog
from structlog.testing import capture_logs

from mtg_mcp_server import request_logging
from mtg_mcp_server.request_logging import ANONYMOUS, CallerLoggingMiddleware, caller_email


def _ctx(tool: str = "budget_upgrade") -> Any:
    return SimpleNamespace(message=SimpleNamespace(name=tool))


def _token(email: str | None) -> Any:
    return SimpleNamespace(claims={"email": email} if email else {})


class TestCallerEmail:
    def test_no_token_is_anonymous(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(request_logging, "get_access_token", lambda: None)
        assert caller_email() == ANONYMOUS

    def test_email_is_lowercased(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            request_logging, "get_access_token", lambda: _token("Friend@Example.com")
        )
        assert caller_email() == "friend@example.com"

    def test_token_without_email_is_anonymous(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(request_logging, "get_access_token", lambda: _token(None))
        assert caller_email() == ANONYMOUS


class TestCallerLoggingMiddleware:
    async def test_success_logs_and_binds_context(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(request_logging, "get_access_token", lambda: _token("a@example.com"))
        inner = structlog.get_logger(service="workflow")

        async def call_next(_ctx: Any) -> str:
            inner.info("inner.event")
            return "result"

        with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as logs:
            out = await CallerLoggingMiddleware().on_call_tool(_ctx(), call_next)

        assert out == "result"
        events = {e["event"]: e for e in logs}
        assert set(events) == {"tool_call.start", "inner.event", "tool_call"}
        for e in logs:
            assert e["email"] == "a@example.com"
            assert e["tool"] == "budget_upgrade"
            assert len(e["request_id"]) == 8
        assert events["tool_call"]["outcome"] == "ok"
        assert "duration_ms" in events["tool_call"]
        # Context does not leak past the call.
        assert structlog.contextvars.get_contextvars() == {}

    async def test_failure_is_logged_and_reraised(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(request_logging, "get_access_token", lambda: None)

        async def call_next(_ctx: Any) -> str:
            raise RuntimeError("boom")

        with (
            capture_logs(processors=[structlog.contextvars.merge_contextvars]) as logs,
            pytest.raises(RuntimeError),
        ):
            await CallerLoggingMiddleware().on_call_tool(_ctx("deck_analysis"), call_next)

        final = next(e for e in logs if e["event"] == "tool_call")
        assert final["outcome"] == "RuntimeError"
        assert final["email"] == ANONYMOUS
        assert final["tool"] == "deck_analysis"
