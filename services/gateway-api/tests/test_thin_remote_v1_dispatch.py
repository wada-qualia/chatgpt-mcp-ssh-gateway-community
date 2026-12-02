from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from gateway_api import mcp_file_write_dispatch as writes
from test_mcp_file_write_dispatch import execution_context, write_lease, write_ports
from test_remote_write_authorization_broker import ActiveFence


def test_guarded_remote_dispatch_selects_v1_and_binds_lease(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = MagicMock()
    db.get.return_value = SimpleNamespace(id="client-a", owner_subject="owner-1")
    lease = write_lease(expected_sha256="a" * 64)
    monkeypatch.setattr(
        writes.agent_coordination_service,
        "validate_write_context",
        MagicMock(return_value=lease),
    )
    monkeypatch.setattr(
        writes.thin_client_manager,
        "supports_remote_write_authorization",
        lambda client_id: client_id == "client-a",
    )
    requests: list[tuple[str, dict | None]] = []
    fence = ActiveFence()
    monkeypatch.setattr(writes, "prepare_intent", MagicMock())
    monkeypatch.setattr(writes, "confirm_intent", MagicMock())

    async def request(
        client_id: str,
        *,
        tool: str,
        arguments: dict,
        timeout_seconds: int,
        authorization_context: dict | None = None,
        prepare_write_intent=None,
    ) -> dict:
        assert client_id == "client-a"
        requests.append((tool, authorization_context))
        if tool == "file_state":
            return {"ok": True, "result": {"exists": True, "sha256": "a" * 64}}
        assert tool == "write_file_v1"
        assert prepare_write_intent is not None
        prepare_write_intent("request-old", "connection-old", "c" * 64)
        assert authorization_context is not None
        assert authorization_context["path"] == "src/a.txt"
        assert authorization_context["lease_context"] == lease
        assert authorization_context["lease_data"] == {
            "room_id": "room-1",
            "agent_id": "agent-1",
            "lease_id": "lease-1",
            "fencing_token": 7,
            "base_commit": "base-head",
            "branch_name": "agent/work",
            "worktree_path": ".worktrees/agent",
            "expected_sha256": "a" * 64,
        }
        assert arguments["path"] == "src/a.txt"
        assert arguments["content"] == "replacement"
        assert "fencing_token" not in arguments
        return {
            "ok": True,
            "_gateway_write_fence": fence,
            "result": {
                "path": "src/a.txt",
                "operation": "write",
                "bytes": 11,
                "bytes_before": 5,
                "bytes_after": 11,
                "before_sha256": "a" * 64,
                "after_sha256": "b" * 64,
            },
        }

    monkeypatch.setattr(writes.thin_client_manager, "request", request)
    ports, persist = write_ports()
    persist.side_effect = lambda *_args, **_kwargs: (
        persist.return_value if fence.is_active() else (_ for _ in ()).throw(
            AssertionError("Lease fence released before provenance commit")
        )
    )
    context = execution_context(tmp_path, db)
    context.settings.gateway_agent_allow_unverified_git_context = True
    result = asyncio.run(
        writes.dispatch_thin_client_file_write(
            {
                "client_id": "client-a",
                "path": "src/a.txt",
                "content": "replacement",
                "room_id": "room-1",
                "agent_id": "agent-1",
                "lease_id": "lease-1",
                "fencing_token": 7,
                "branch_name": "agent/work",
                "base_commit": "base-head",
                "worktree_path": ".worktrees/agent",
                "expected_sha256": "a" * 64,
            },
            context,
            ports,
        )
    )
    assert [item[0] for item in requests] == ["file_state", "write_file_v1"]
    assert result["structuredContent"]["file_change_id"] == "change-1"
    persist.assert_called_once()
    assert not fence.is_active()


def test_v1_dispatch_prepares_then_confirms_intent_with_provenance(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db = MagicMock()
    db.get.return_value = SimpleNamespace(id="client-a", owner_subject="owner-1")
    lease = write_lease(expected_sha256="a" * 64)
    monkeypatch.setattr(writes.agent_coordination_service, "validate_write_context", MagicMock(return_value=lease))
    monkeypatch.setattr(writes.thin_client_manager, "supports_remote_write_authorization", lambda _client_id: True)
    prepared = MagicMock()
    confirmed = MagicMock()
    unknown = MagicMock()
    monkeypatch.setattr(writes, "prepare_intent", prepared, raising=False)
    monkeypatch.setattr(writes, "confirm_intent", confirmed, raising=False)
    monkeypatch.setattr(writes, "mark_unknown", unknown, raising=False)
    fence = ActiveFence()

    async def request(client_id, *, tool, arguments, timeout_seconds, authorization_context=None, prepare_write_intent=None):
        if tool == "file_state":
            return {"ok": True, "result": {"exists": True, "sha256": "a" * 64}}
        assert tool == "write_file_v1"
        assert prepare_write_intent is not None
        prepare_write_intent("request-a", "connection-a", "b" * 64)
        assert prepared.call_count == 1
        return {"ok": True, "_gateway_write_fence": fence, "result": {"path": "src/a.txt", "operation": "write", "bytes": 11, "before_sha256": "a" * 64, "after_sha256": "c" * 64}}

    monkeypatch.setattr(writes.thin_client_manager, "request", request)
    ports, persist = write_ports()
    context = execution_context(tmp_path, db)
    context.settings.gateway_agent_allow_unverified_git_context = True
    result = asyncio.run(writes.dispatch_thin_client_file_write({"client_id": "client-a", "path": "src/a.txt", "content": "replacement", "room_id": "room-1", "agent_id": "agent-1", "lease_id": "lease-1", "fencing_token": 7, "base_commit": "base-head", "branch_name": "agent/work", "worktree_path": ".worktrees/agent", "expected_sha256": "a" * 64}, context, ports))
    assert prepared.call_args.kwargs["request_id"] == "request-a"
    assert prepared.call_args.kwargs["connection_instance_id"] == "connection-a"
    assert prepared.call_args.kwargs["arguments_sha256"] == "b" * 64
    assert persist.call_args.kwargs["commit"] is False
    assert confirmed.call_args.kwargs == {"owner_subject": "owner-1", "request_id": "request-a", "after_sha256": "c" * 64, "file_change_id": "change-1", "verified_receipt": True}
    assert result["structuredContent"]["file_change_id"] == "change-1"
    unknown.assert_not_called()
    assert not fence.is_active()
