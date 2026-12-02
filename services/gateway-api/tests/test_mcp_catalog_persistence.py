from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from gateway_api.mcp_catalog_persistence import persist_catalog_snapshot
from gateway_api.models import McpTool


def catalog_context(
    existing_tools: list[SimpleNamespace] | None = None,
) -> tuple[MagicMock, SimpleNamespace, MagicMock, MagicMock]:
    db = MagicMock()
    db.query.return_value.filter.return_value.all.return_value = existing_tools or []
    server = SimpleNamespace(
        id="server-1",
        catalog_generation=3,
        last_catalog_refreshed_at=None,
        status="discovering",
        negotiated_protocol_version=None,
        last_connected_at=None,
        updated_at=None,
    )
    record_revision = MagicMock()
    emit_event = MagicMock()
    return db, server, record_revision, emit_event


def persist(
    db: MagicMock,
    server: SimpleNamespace,
    record_revision: MagicMock,
    emit_event: MagicMock,
    *,
    prepared: list[dict[str, object]] | None = None,
    tools_list_changed_seen: bool = True,
) -> dict[str, object]:
    return persist_catalog_snapshot(
        db,
        owner_subject="tenant-a",
        actor_subject="operator-a",
        server=server,
        catalog_generation=4,
        protocol_version="2025-06-18",
        prepared=prepared if prepared is not None else [],
        tools_list_changed_seen=tools_list_changed_seen,
        record_tool_revision=record_revision,
        emit_event=emit_event,
    )


def prepared_tool(name: str) -> dict[str, object]:
    return {
        "upstream_name": name,
        "input_schema": {"type": "object"},
        "output_schema": None,
        "title": name,
        "description": name,
        "annotations": {},
        "icons": [],
        "execution": {},
        "component_meta": {},
    }


def test_catalog_reconciliation_commits_server_revision_and_audit_together() -> None:
    missing = SimpleNamespace(
        id="old-tool",
        lifecycle_state="active",
        version=4,
        updated_at=None,
    )
    db, server, record_revision, emit_event = catalog_context([missing])
    record_revision.return_value = (SimpleNamespace(id="new-tool"), object(), True)
    result = persist(
        db,
        server,
        record_revision,
        emit_event,
        prepared=[prepared_tool("inspect")],
    )
    assert result == {
        "server": server,
        "tool_count": 1,
        "created_revision_count": 1,
        "missing_tool_count": 1,
    }
    assert missing.lifecycle_state == "missing"
    assert missing.version == 5
    assert missing.updated_at is not None
    assert server.catalog_generation == 4
    assert server.status == "online"
    assert server.negotiated_protocol_version == "2025-06-18"
    assert server.last_catalog_refreshed_at is not None
    db.query.assert_called_once_with(McpTool)
    record_revision.assert_called_once()
    kwargs = record_revision.call_args.kwargs
    assert kwargs["commit"] is False
    assert kwargs["emit_revision_event"] is False
    assert kwargs["update_server_catalog"] is False
    assert kwargs["owner_subject"] == "tenant-a"
    assert kwargs["actor_subject"] == "operator-a"
    assert emit_event.call_count == 1
    event = emit_event.call_args.kwargs
    assert event["event_type"] == "gateway.mcp.catalog.refreshed.v1"
    assert event["commit"] is False
    assert event["payload"]["created_revision_count"] == 1
    assert event["payload"]["missing_tool_count"] == 1
    assert event["payload"]["tools_list_changed_seen"] is True
    db.commit.assert_called_once_with()
    db.refresh.assert_called_once_with(server)
    db.rollback.assert_not_called()


def test_empty_catalog_marks_unobserved_tool_missing() -> None:
    old = SimpleNamespace(
        id="old-tool",
        lifecycle_state="active",
        version=1,
        updated_at=None,
    )
    db, server, record_revision, emit_event = catalog_context([old])
    result = persist(
        db, server, record_revision, emit_event, tools_list_changed_seen=False
    )
    assert result["tool_count"] == 0
    assert result["created_revision_count"] == 0
    assert result["missing_tool_count"] == 1
    assert old.version == 2
    record_revision.assert_not_called()
    assert emit_event.call_args.kwargs["payload"]["tools_list_changed_seen"] is False
    db.commit.assert_called_once()


def test_existing_revision_is_not_counted_as_new() -> None:
    db, server, record_revision, emit_event = catalog_context()
    record_revision.return_value = (SimpleNamespace(id="known"), object(), False)
    result = persist(
        db,
        server,
        record_revision,
        emit_event,
        prepared=[prepared_tool("known")],
    )
    assert result["created_revision_count"] == 0
    assert result["missing_tool_count"] == 0
    db.commit.assert_called_once()


def test_revision_failure_rolls_back_without_event_or_commit() -> None:
    db, server, record_revision, emit_event = catalog_context()
    record_revision.side_effect = RuntimeError("revision rejected")
    with pytest.raises(RuntimeError, match="revision rejected"):
        persist(
            db,
            server,
            record_revision,
            emit_event,
            prepared=[prepared_tool("inspect")],
        )
    db.rollback.assert_called_once()
    db.commit.assert_not_called()
    emit_event.assert_not_called()


def test_audit_failure_rolls_back_catalog_transaction() -> None:
    db, server, record_revision, emit_event = catalog_context()
    emit_event.side_effect = RuntimeError("outbox unavailable")
    with pytest.raises(RuntimeError, match="outbox unavailable"):
        persist(db, server, record_revision, emit_event)
    db.rollback.assert_called_once()
    db.commit.assert_not_called()
    db.refresh.assert_not_called()


def test_commit_failure_rolls_back_without_refreshing_server() -> None:
    db, server, record_revision, emit_event = catalog_context()
    db.commit.side_effect = RuntimeError("storage failed")
    with pytest.raises(RuntimeError, match="storage failed"):
        persist(db, server, record_revision, emit_event)
    emit_event.assert_called_once()
    db.rollback.assert_called_once()
    db.refresh.assert_not_called()
