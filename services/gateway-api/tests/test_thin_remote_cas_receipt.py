from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from gateway_api import mcp_file_write_dispatch as writes
from gateway_api.mcp_execution_context import McpExecutionContext
from test_mcp_file_write_dispatch import write_lease, write_ports


@pytest.mark.parametrize(
    ("guard", "before"),
    [
        ("sha", "b" * 64),
        ("absent", "b" * 64),
    ],
)
def test_thin_guarded_write_rejects_inconsistent_remote_cas_receipt(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    guard: str,
    before: str,
) -> None:
    db = MagicMock()
    db.get.return_value = SimpleNamespace(id="client-1", owner_subject="owner-1")
    lease = (
        write_lease(expected_sha256="a" * 64)
        if guard == "sha"
        else write_lease(expected_absent=True)
    )
    monkeypatch.setattr(
        writes.agent_coordination_service,
        "validate_write_context",
        MagicMock(return_value=lease),
    )
    calls: list[str] = []

    async def request(
        _client_id: str,
        *,
        tool: str,
        arguments: dict[str, object],
        timeout_seconds: int,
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
        if tool == "file_state":
            return {
                "ok": True,
                "result": {
                    "exists": guard == "sha",
                    "sha256": "a" * 64 if guard == "sha" else None,
                },
            }
        return {
            "ok": True,
            "result": {
                "path": "src/file.py",
                "operation": "write",
                "bytes": 3,
                "bytes_before": 3 if guard == "sha" else 0,
                "bytes_after": 3,
                "before_sha256": before,
                "after_sha256": "c" * 64,
            },
        }

    monkeypatch.setattr(writes.thin_client_manager, "request", request)
    ports, persist = write_ports()
    ports = replace(ports, bounded_timeout=lambda *_args: 5)
    ctx = McpExecutionContext(
        user=SimpleNamespace(subject="owner-1", username="operator"),
        db=db,
        settings=SimpleNamespace(gateway_agent_allow_unverified_git_context=False),
        upstream=object(),
        tool_call_id="call-1",
        chat_context_id="chat-1",
    )
    arguments = {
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
        "expected_sha256": "a" * 64 if guard == "sha" else None,
        "expected_absent": guard == "absent",
    }
    with pytest.raises(HTTPException) as error:
        asyncio.run(writes.dispatch_thin_client_file_write(arguments, ctx, ports))
    assert error.value.status_code == 409
    assert "precondition" in str(error.value.detail).lower()
    assert calls == ["git_state", "file_state", "write_file"]
    persist.assert_not_called()
