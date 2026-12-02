from __future__ import annotations

import asyncio
import hashlib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from gateway_api import mcp_file_write_dispatch as writes
from gateway_api.agent_coordination import WriteLeaseContext
from gateway_api.mcp_execution_context import McpExecutionContext
from gateway_api.routers import mcp


def execution_context(
    tmp_path: Path, db: MagicMock | None = None
) -> McpExecutionContext:
    return McpExecutionContext(
        user=SimpleNamespace(subject="owner-1", username="operator"),
        db=db if db is not None else MagicMock(),
        settings=SimpleNamespace(
            workspace_root=str(tmp_path),
            max_file_write_bytes=8,
            max_command_timeout_seconds=120,
            gateway_agent_allow_unverified_git_context=False,
        ),
        upstream=object(),
        tool_call_id="call-1",
        chat_context_id="chat-1",
    )


def write_ports() -> tuple[writes.FileWriteToolPorts, MagicMock]:
    persist = MagicMock(return_value=SimpleNamespace(id="change-1"))
    return replace(mcp._file_write_ports(), persist_file_change=persist), persist


def write_lease(
    *, expected_sha256: str | None = None, expected_absent: bool = False
) -> WriteLeaseContext:
    return WriteLeaseContext(
        room_id="room-1",
        agent_id="agent-1",
        lease_id="lease-1",
        fencing_token=7,
        base_commit="base-head",
        branch_name="agent/work",
        worktree_path=".worktrees/agent",
        expected_head="base-head",
        expected_sha256=expected_sha256,
        expected_absent=expected_absent,
    )


def test_server_write_persists_auditable_hashes_and_context(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        writes.agent_coordination_service,
        "validate_write_context",
        MagicMock(return_value=None),
    )
    ctx = execution_context(tmp_path)
    ports, persist = write_ports()
    result = writes.dispatch_server_file_write(
        {"path": "src/test.txt", "content": "hello"}, ctx, ports
    )
    target = tmp_path / "users" / "operator" / "src" / "test.txt"

    assert target.read_text() == "hello"
    assert result["structuredContent"]["file_change_id"] == "change-1"
    assert (
        result["structuredContent"]["after_sha256"]
        == hashlib.sha256(b"hello").hexdigest()
    )
    assert persist.call_args.kwargs["origin"] == "server"
    assert persist.call_args.kwargs["tool_call_id"] == "call-1"
    assert persist.call_args.kwargs["chat_context_id"] == "chat-1"
    assert persist.call_args.kwargs["structured"]["diff"]["suppressed"] is True


def test_server_write_lease_sha_precondition_prevents_mutation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    existing = tmp_path / "users" / "operator" / "src" / "test.txt"
    existing.parent.mkdir(parents=True)
    existing.write_text("old")
    lease = write_lease(expected_sha256="f" * 64)
    monkeypatch.setattr(
        writes.agent_coordination_service,
        "validate_write_context",
        MagicMock(return_value=lease),
    )
    ports, persist = write_ports()
    ports = replace(
        ports,
        local_git_state=MagicMock(return_value={"head": "base-head"}),
        validate_git_state=MagicMock(),
    )
    with pytest.raises(HTTPException) as error:
        writes.dispatch_server_file_write(
            {"path": "src/test.txt", "content": "new"},
            execution_context(tmp_path),
            ports,
        )
    assert error.value.status_code == 409
    assert error.value.detail == "File precondition failed: sha256 mismatch"
    assert existing.read_text() == "old"
    ports.validate_git_state.assert_called_once()
    persist.assert_not_called()


def test_server_write_rejects_expected_absent_precondition(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    existing = tmp_path / "users" / "operator" / "existing.txt"
    existing.parent.mkdir(parents=True)
    existing.write_text("old")
    monkeypatch.setattr(
        writes.agent_coordination_service,
        "validate_write_context",
        MagicMock(return_value=write_lease(expected_absent=True)),
    )
    ports, persist = write_ports()
    ports = replace(
        ports,
        local_git_state=MagicMock(return_value={}),
        validate_git_state=MagicMock(),
    )
    with pytest.raises(HTTPException) as error:
        writes.dispatch_server_file_write(
            {"path": "existing.txt", "content": "new"},
            execution_context(tmp_path),
            ports,
        )
    assert error.value.status_code == 409
    assert existing.read_text() == "old"
    persist.assert_not_called()


def test_server_write_enforces_size_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        writes.agent_coordination_service,
        "validate_write_context",
        MagicMock(return_value=None),
    )
    ports, persist = write_ports()
    with pytest.raises(HTTPException) as error:
        writes.dispatch_server_file_write(
            {"path": "too-large.txt", "content": "ninechars"},
            execution_context(tmp_path),
            ports,
        )
    assert error.value.status_code == 413
    assert not (tmp_path / "users" / "operator" / "too-large.txt").exists()
    persist.assert_not_called()


def test_thin_write_rejects_cross_owner_before_remote_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = MagicMock()
    db.get.return_value = SimpleNamespace(id="client-1", owner_subject="another-owner")
    request = AsyncMock()
    monkeypatch.setattr(writes.thin_client_manager, "request", request)
    ports, persist = write_ports()
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            writes.dispatch_thin_client_file_write(
                {"client_id": "client-1"}, execution_context(tmp_path, db), ports
            )
        )
    assert error.value.status_code == 404
    request.assert_not_awaited()
    persist.assert_not_called()


def test_thin_guarded_write_checks_git_state_and_sha_before_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = MagicMock()
    db.get.return_value = SimpleNamespace(id="client-1", owner_subject="owner-1")
    lease = write_lease(expected_sha256="a" * 64)
    monkeypatch.setattr(
        writes.agent_coordination_service,
        "validate_write_context",
        MagicMock(return_value=lease),
    )
    calls: list[tuple[str, dict[str, object]]] = []

    async def fake_request(
        client_id: str, *, tool: str, arguments: dict[str, object], timeout_seconds: int
    ) -> dict[str, object]:
        assert client_id == "client-1"
        assert timeout_seconds == 5
        calls.append((tool, arguments))
        if tool == "git_state":
            return {
                "ok": True,
                "result": {
                    "toplevel": ".worktrees/agent",
                    "branch_name": "agent/work",
                    "head": "base-head",
                    "base_commit": "base-head",
                    "base_is_ancestor": True,
                },
            }
        if tool == "file_state":
            return {"ok": True, "result": {"exists": True, "sha256": "a" * 64}}
        return {
            "ok": True,
            "result": {
                "path": "src/file.py",
                "operation": "write",
                "bytes": 3,
                "bytes_before": 3,
                "bytes_after": 3,
                "before_sha256": "a" * 64,
                "after_sha256": "b" * 64,
            },
        }

    monkeypatch.setattr(writes.thin_client_manager, "request", fake_request)
    ports, persist = write_ports()
    ports = replace(ports, bounded_timeout=MagicMock(return_value=5))
    ctx = execution_context(tmp_path, db)
    result = asyncio.run(
        writes.dispatch_thin_client_file_write(
            {
                "client_id": "client-1",
                "path": "src/file.py",
                "content": "new",
                "lease_id": "lease-1",
                "room_id": "room-1",
                "agent_id": "agent-1",
                "fencing_token": 7,
                "branch_name": "agent/work",
                "base_commit": "base-head",
                "worktree_path": ".worktrees/agent",
                "expected_sha256": "a" * 64,
            },
            ctx,
            ports,
        )
    )

    assert [name for name, _ in calls] == ["git_state", "file_state", "write_file"]
    forwarded = calls[-1][1]
    assert forwarded["expected_sha256"] == "a" * 64
    assert forwarded["content"] == "new"
    assert "lease_id" not in forwarded
    assert "fencing_token" not in forwarded
    assert "worktree_path" not in forwarded
    assert result["structuredContent"]["file_change_id"] == "change-1"
    assert persist.call_args.kwargs["lease_context"] is lease
    assert persist.call_args.kwargs["chat_context_id"] == "chat-1"


def test_thin_guarded_write_refuses_stale_file_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = MagicMock()
    db.get.return_value = SimpleNamespace(id="client-1", owner_subject="owner-1")
    monkeypatch.setattr(
        writes.agent_coordination_service,
        "validate_write_context",
        MagicMock(return_value=write_lease(expected_sha256="a" * 64)),
    )
    calls: list[str] = []

    async def fake_request(
        client_id: str, *, tool: str, arguments: dict[str, object], timeout_seconds: int
    ) -> dict[str, object]:
        calls.append(tool)
        if tool == "git_state":
            return {
                "ok": True,
                "result": {
                    "toplevel": ".worktrees/agent",
                    "branch_name": "agent/work",
                    "head": "base-head",
                    "base_commit": "base-head",
                    "base_is_ancestor": True,
                },
            }
        return {"ok": True, "result": {"exists": True, "sha256": "wrong"}}

    monkeypatch.setattr(writes.thin_client_manager, "request", fake_request)
    ports, persist = write_ports()
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            writes.dispatch_thin_client_file_write(
                {"client_id": "client-1", "path": "src/file.py"},
                execution_context(tmp_path, db),
                ports,
            )
        )
    assert error.value.status_code == 409
    assert calls == ["git_state", "file_state"]
    persist.assert_not_called()


def test_thin_write_error_preserves_mcp_is_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = MagicMock()
    db.get.return_value = SimpleNamespace(id="client-1", owner_subject="owner-1")
    monkeypatch.setattr(
        writes.agent_coordination_service,
        "validate_write_context",
        MagicMock(return_value=None),
    )
    monkeypatch.setattr(
        writes.thin_client_manager,
        "request",
        AsyncMock(return_value={"ok": False, "error": "disconnected"}),
    )
    ports, persist = write_ports()
    result = asyncio.run(
        writes.dispatch_thin_client_file_write(
            {"client_id": "client-1", "path": "src/file.py"},
            execution_context(tmp_path, db),
            ports,
        )
    )
    assert result["isError"] is True
    assert result["structuredContent"]["error"] == "disconnected"
    persist.assert_not_called()
