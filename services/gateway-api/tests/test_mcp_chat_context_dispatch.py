from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from gateway_api import mcp_chat_context_dispatch as dispatch
from gateway_api.mcp_chat_context import McpChatContextAdmissionError


@pytest.mark.parametrize(
    ("name", "attributes", "expected"),
    [
        (
            "chat_context_start",
            {"title": "Development", "model_id": "model-one"},
            {"title": "Development", "model_id": "model-one"},
        ),
        (
            "chat_context_update",
            {"chat_context": "AB12", "title": "Updated", "model_id": "model-two"},
            {"code": "AB12", "title": "Updated", "model_id": "model-two"},
        ),
        (
            "chat_context_refresh",
            {"previous_chat_context": "AB12"},
            {"previous_chat_context": "AB12"},
        ),
    ],
)
def test_chat_context_dispatch_preserves_arguments(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    attributes: dict[str, str],
    expected: dict[str, str],
) -> None:
    called: dict[str, object] = {}

    def record_call(
        db: object, settings: object, **kwargs: object
    ) -> dict[str, object]:
        called.update(kwargs)
        return {"status": "ok"}

    monkeypatch.setattr(
        dispatch,
        {
            "chat_context_start": "start_chat_context",
            "chat_context_update": "update_chat_context",
            "chat_context_refresh": "refresh_chat_context",
        }[name],
        record_call,
    )
    result = dispatch.dispatch_chat_context_tool(
        name,
        attributes,
        owner_subject="user-1",
        db=object(),
        settings=object(),
    )

    assert result.payload == {"status": "ok"}
    assert not result.is_error
    assert called["owner_subject"] == "user-1"
    assert called["telemetry"] is None
    for key, value in expected.items():
        assert called[key] == value


def test_chat_context_dispatch_preserves_admission_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reject(*args: object, **kwargs: object) -> None:
        raise McpChatContextAdmissionError(
            error_code="CHAT_CONTEXT_UNKNOWN",
            message="Unavailable",
            recovery_tool="chat_context_start",
            retry_original_call=False,
        )

    monkeypatch.setattr(dispatch, "start_chat_context", reject)
    result = dispatch.dispatch_chat_context_tool(
        "chat_context_start",
        {},
        owner_subject="user-1",
        db=object(),
        settings=object(),
    )

    assert result.is_error
    assert result.payload == {
        "error": "Unavailable",
        "error_code": "CHAT_CONTEXT_UNKNOWN",
        "recovery_tool": "chat_context_start",
        "retry_original_call": False,
    }


def test_chat_context_dispatch_rejects_invalid_refresh() -> None:
    rejections: list[str] = []
    telemetry = SimpleNamespace(record_rejection=rejections.append)

    result = dispatch.dispatch_chat_context_tool(
        "chat_context_refresh",
        {"previous_chat_context": None},
        owner_subject="user-1",
        db=object(),
        settings=object(),
        telemetry=telemetry,
    )

    assert result.is_error
    assert result.payload["error_code"] == "CHAT_CONTEXT_INVALID"
    assert result.payload["retry_original_call"] is False
    assert rejections == ["invalid"]


def test_chat_context_dispatch_rejects_unsupported_tool() -> None:
    with pytest.raises(ValueError, match="Unsupported chat context tool"):
        dispatch.dispatch_chat_context_tool(
            "ssh_device_run_command",
            {},
            owner_subject="user-1",
            db=object(),
            settings=object(),
        )


@pytest.mark.parametrize("is_error", [False, True])
def test_mcp_router_preserves_dispatch_result(
    monkeypatch: pytest.MonkeyPatch,
    is_error: bool,
) -> None:
    from gateway_api.routers import mcp

    captured: dict[str, object] = {}
    payload = (
        {"error": "Unavailable", "error_code": "CHAT_CONTEXT_UNKNOWN"}
        if is_error
        else {"status": "ready"}
    )

    def fake_dispatch(
        name: str, args: dict[str, object], **kwargs: object
    ) -> dispatch.ChatContextToolOutcome:
        captured.update(kwargs)
        assert name == "chat_context_refresh"
        assert args == {"previous_chat_context": "AB12"}
        return dispatch.ChatContextToolOutcome(payload=payload, is_error=is_error)

    monkeypatch.setattr(mcp, "dispatch_chat_context_tool", fake_dispatch)
    result = asyncio.run(
        mcp._call_tool(
            "chat_context_refresh",
            {"previous_chat_context": "AB12"},
            SimpleNamespace(subject="user-1"),
            object(),
            object(),
            upstream=object(),
        )
    )

    assert result["isError"] is is_error
    assert result["structuredContent"]["ok"] is (not is_error)
    assert captured["owner_subject"] == "user-1"
    for key, value in payload.items():
        assert result["structuredContent"][key] == value
