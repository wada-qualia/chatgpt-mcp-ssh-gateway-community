from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from gateway_api import mcp_domain_dispatch as domain
from gateway_api import mcp_monitoring_dispatch as monitoring
from gateway_api.mcp_execution_context import McpExecutionContext
from gateway_api.routers import mcp


def execution_context(
    db: object | None = None,
    chat_context_id: str | None = "context-1",
) -> McpExecutionContext:
    return McpExecutionContext(
        user=SimpleNamespace(subject="owner-1"),
        db=db if db is not None else MagicMock(),
        settings=SimpleNamespace(gateway_mcp_action_preparation_ttl_seconds=75),
        upstream=object(),
        tool_call_id="gateway-call-1",
        chat_context_id=chat_context_id,
    )


@pytest.mark.parametrize(
    ("family", "tool_name", "handler_name"),
    [
        ("collaboration", "collab_tool", "call_agent_collaboration_tool"),
        ("coordination", "coord_tool", "call_agent_coordination_tool"),
        ("autonomy", "autonomy_tool", "call_agent_autonomy_tool"),
        ("federation", "mcp_catalog_search", "call_mcp_federation_broker_tool"),
    ],
)
def test_domain_dispatch_forwards_exact_execution_context(
    monkeypatch: pytest.MonkeyPatch,
    family: str,
    tool_name: str,
    handler_name: str,
) -> None:
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    async def handler(*args: object, **kwargs: object) -> dict[str, str]:
        calls.append((args, kwargs))
        return {"result": "ready"}

    monkeypatch.setattr(domain, handler_name, handler)
    ctx = execution_context()
    result = asyncio.run(
        domain.dispatch_domain_tool(family, tool_name, {"value": 4}, ctx)
    )

    assert result == {"result": "ready"}
    assert len(calls) == 1
    args, kwargs = calls[0]
    if family == "federation":
        assert args == (tool_name, {"value": 4})
        assert kwargs == {
            "user": ctx.user,
            "db": ctx.db,
            "upstream": ctx.upstream,
            "preparation_ttl_seconds": 75,
            "gateway_tool_call_id": "gateway-call-1",
        }
    else:
        assert args == (tool_name, {"value": 4}, ctx.user, ctx.db)
        assert kwargs == {}


def test_domain_dispatch_resolves_registered_families() -> None:
    definitions = {
        "collaboration": domain.agent_collaboration_tool_names(),
        "coordination": domain.agent_coordination_tool_names(),
        "autonomy": domain.agent_autonomy_tool_names(),
        "federation": domain.mcp_federation_broker_tool_names(),
    }
    for family, names in definitions.items():
        assert names
        assert domain.resolve_domain_tool_family(next(iter(names))) == family
    assert domain.resolve_domain_tool_family("not-a-gateway-tool") is None


def test_domain_dispatch_rejects_unknown_family() -> None:
    with pytest.raises(ValueError, match="Unsupported MCP tool family"):
        asyncio.run(
            domain.dispatch_domain_tool("unknown", "test", {}, execution_context())
        )


def test_router_wraps_domain_outcome_without_changing_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: dict[str, object] = {}

    async def execute(
        family: str,
        name: str,
        args: dict[str, object],
        ctx: McpExecutionContext,
    ) -> dict[str, object]:
        received.update(family=family, name=name, args=args, context=ctx)
        return {"value": 18}

    monkeypatch.setattr(mcp, "resolve_domain_tool_family", lambda name: "autonomy")
    monkeypatch.setattr(mcp, "dispatch_domain_tool", execute)
    ctx = execution_context()
    response = asyncio.run(
        mcp._call_tool(
            "agent_tool",
            {"input": 12},
            ctx.user,
            ctx.db,
            ctx.settings,
            upstream=ctx.upstream,
            tool_call_id=ctx.tool_call_id,
            chat_context_id=ctx.chat_context_id,
        )
    )

    assert received["family"] == "autonomy"
    assert received["name"] == "agent_tool"
    assert received["args"] == {"input": 12}
    assert received["context"].chat_context_id == "context-1"
    assert response["isError"] is False
    assert response["structuredContent"]["value"] == 18


def mock_session(
    owner_subject: str = "owner-1",
    chat_context_id: str = "context-1",
) -> SimpleNamespace:
    now = datetime(2026, 11, 15, tzinfo=UTC)
    return SimpleNamespace(
        id="session-1",
        owner_subject=owner_subject,
        chat_context_id=chat_context_id,
        origin="local",
        resource_id=None,
        name="test",
        command="whoami",
        cwd=".",
        status="completed",
        pid=None,
        exit_code=0,
        line_count=1,
        truncated=False,
        created_at=now,
        started_at=now,
        completed_at=now,
        updated_at=now,
    )


@pytest.mark.parametrize(
    ("owner", "chat", "expected_status"),
    [
        ("owner-1", "context-1", 200),
        ("owner-2", "context-1", 404),
        ("owner-1", "context-2", 404),
    ],
)
def test_monitoring_denies_cross_owner_and_cross_context_sessions(
    owner: str,
    chat: str,
    expected_status: int,
) -> None:
    db = MagicMock()
    db.get.return_value = mock_session(owner, chat)
    ctx = execution_context(db)
    if expected_status == 404:
        with pytest.raises(HTTPException) as error:
            asyncio.run(
                monitoring.dispatch_monitoring_tool(
                    "monitoring_get_session", {"session_id": "session-1"}, ctx
                )
            )
        assert error.value.status_code == 404
        assert error.value.detail == "Command session not found"
    else:
        result = asyncio.run(
            monitoring.dispatch_monitoring_tool(
                "monitoring_get_session", {"session_id": "session-1"}, ctx
            )
        )
        assert result["session"]["session_id"] == "session-1"
        assert result["session"]["status"] == "completed"


def test_monitoring_read_forwards_scoped_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    db.get.return_value = mock_session()
    ctx = execution_context(db)
    window = MagicMock(return_value={"lines": [{"text": "ok"}]})
    monkeypatch.setattr(monitoring.monitoring_service, "output_window", window)

    result = asyncio.run(
        monitoring.dispatch_monitoring_tool(
            "monitoring_read_output",
            {"session_id": "session-1", "start_line": 2, "limit": 7, "tail": 4},
            ctx,
        )
    )

    assert result == {"output": {"lines": [{"text": "ok"}]}}
    assert window.call_args.kwargs["owner_subject"] == "owner-1"
    assert window.call_args.kwargs["tool_call_id"] == "gateway-call-1"
    assert window.call_args.kwargs["start_line"] == 2
    assert window.call_args.kwargs["limit"] == 7
    assert window.call_args.kwargs["tail"] == 4


def test_monitoring_termination_never_reaches_other_owners(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    db.get.return_value = mock_session("other-owner")
    request = AsyncMock()
    terminate = AsyncMock()
    monkeypatch.setattr(monitoring.thin_client_manager, "request", request)
    monkeypatch.setattr(monitoring.monitoring_service, "terminate", terminate)
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            monitoring.dispatch_monitoring_tool(
                "monitoring_terminate_session",
                {"session_id": "session-1"},
                execution_context(db),
            )
        )
    assert error.value.status_code == 404
    request.assert_not_awaited()
    terminate.assert_not_awaited()


def test_monitoring_rejects_unregistered_tool() -> None:
    with pytest.raises(ValueError, match="Unsupported monitoring tool"):
        asyncio.run(
            monitoring.dispatch_monitoring_tool(
                "run_cli_command", {}, execution_context()
            )
        )


def test_monitoring_listing_retains_owner_context_and_limit() -> None:
    db = MagicMock()
    query = db.query.return_value
    query.filter.return_value = query
    query.order_by.return_value = query
    query.limit.return_value = query
    query.all.return_value = [mock_session()]
    result = asyncio.run(
        monitoring.dispatch_monitoring_tool(
            "monitoring_list_sessions",
            {"status": "completed"},
            execution_context(db),
        )
    )

    assert result["sessions"][0]["session_id"] == "session-1"
    assert query.filter.call_count == 3
    query.limit.assert_called_once_with(20)


def test_monitoring_thin_client_failure_preserves_lost_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    session = mock_session()
    session.origin = "thin_client"
    session.resource_id = "client-1"
    lost = mock_session()
    lost.status = "lost"
    db.get.side_effect = [session, lost]
    request = AsyncMock(side_effect=HTTPException(status_code=502, detail="offline"))
    finish = MagicMock()
    terminate = AsyncMock()
    monkeypatch.setattr(monitoring.thin_client_manager, "request", request)
    monkeypatch.setattr(monitoring.monitoring_service, "finish_session", finish)
    monkeypatch.setattr(monitoring.monitoring_service, "terminate", terminate)

    result = asyncio.run(
        monitoring.dispatch_monitoring_tool(
            "monitoring_terminate_session",
            {"session_id": "session-1", "force": True},
            execution_context(db),
        )
    )

    request.assert_awaited_once_with(
        "client-1",
        tool="terminate_session",
        arguments={"session_id": "session-1", "force": True},
        timeout_seconds=10,
    )
    finish.assert_called_once_with(
        "session-1",
        status_value="lost",
        exit_code=None,
        meta={"terminate_error": "offline"},
    )
    db.expire_all.assert_called_once()
    terminate.assert_not_awaited()
    assert result["session"]["status"] == "lost"


def test_monitoring_local_termination_preserves_force(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    session = mock_session()
    db.get.return_value = session
    terminated = mock_session()
    terminated.status = "terminated"
    terminate = AsyncMock(return_value=terminated)
    monkeypatch.setattr(monitoring.monitoring_service, "terminate", terminate)

    result = asyncio.run(
        monitoring.dispatch_monitoring_tool(
            "monitoring_terminate_session",
            {"session_id": "session-1", "force": True},
            execution_context(db),
        )
    )

    terminate.assert_awaited_once_with(db, session=session, force=True)
    assert result["session"]["status"] == "terminated"
