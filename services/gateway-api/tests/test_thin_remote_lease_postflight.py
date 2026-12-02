from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from gateway_api import mcp_file_write_dispatch as writes
from gateway_api.agent_coordination import agent_coordination_service
from gateway_api.database import Base
from gateway_api.models import AgentInstance, CollaborationRoom, ThinClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from test_agent_lease_db_integration import _acquire
from test_mcp_file_write_dispatch import execution_context, write_lease, write_ports


@pytest.mark.parametrize("change", ["revoked", "reassigned"])
def test_remote_write_does_not_record_success_after_lease_change(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: str
) -> None:
    db = MagicMock()
    db.get.return_value = SimpleNamespace(id="client-1", owner_subject="owner-1")
    granted = write_lease(expected_sha256="a" * 64)
    if change == "revoked":
        recheck = HTTPException(status_code=409, detail="Lease is revoked")
    else:
        recheck = replace(granted, lease_id="lease-2", fencing_token=8)
    validate = MagicMock(side_effect=[granted, recheck])
    monkeypatch.setattr(
        writes.agent_coordination_service, "validate_write_context", validate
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
                "result": {"exists": True, "sha256": "a" * 64},
            }
        return {
            "ok": True,
            "result": {
                "path": "src/file.py",
                "operation": "write",
                "bytes": 3,
                "bytes_before": 3,
                "bytes_after": 3,
                "before_sha256": "a" * 64,
                "after_sha256": "c" * 64,
            },
        }

    monkeypatch.setattr(writes.thin_client_manager, "request", request)
    ports, persist = write_ports()
    context = execution_context(tmp_path, db)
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
        "expected_sha256": "a" * 64,
    }
    with pytest.raises(HTTPException) as error:
        asyncio.run(writes.dispatch_thin_client_file_write(arguments, context, ports))

    assert error.value.status_code == 409
    assert "unknown" in str(error.value.detail).lower()
    assert calls == ["git_state", "file_state", "write_file"]
    assert validate.call_count == 2
    assert validate.call_args.kwargs["lock_lease"] is True
    db.expire_all.assert_called_once()
    persist.assert_not_called()


def test_remote_write_requires_fresh_lease_before_provenance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = MagicMock()
    db.get.return_value = SimpleNamespace(id="client-1", owner_subject="owner-1")
    granted = write_lease(expected_sha256="a" * 64)
    validate = MagicMock(return_value=granted)
    monkeypatch.setattr(
        writes.agent_coordination_service, "validate_write_context", validate
    )

    async def request(
        _client_id: str,
        *,
        tool: str,
        arguments: dict[str, object],
        timeout_seconds: int,
    ) -> dict[str, object]:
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
                "after_sha256": "c" * 64,
            },
        }

    monkeypatch.setattr(writes.thin_client_manager, "request", request)
    ports, persist = write_ports()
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
        "expected_sha256": "a" * 64,
    }
    asyncio.run(
        writes.dispatch_thin_client_file_write(
            arguments, execution_context(tmp_path, db), ports
        )
    )
    assert validate.call_count == 2
    assert validate.call_args.kwargs["lock_lease"] is True
    db.expire_all.assert_called_once()
    persist.assert_called_once()


def test_real_db_rejects_provenance_after_remote_lease_revocation(
    sqlite_lease_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with Session(sqlite_lease_engine) as db:
        db.add(
            ThinClient(
                id="client-1",
                owner_subject="tenant-a",
                hostname="fixture-host",
                directory="workspace",
                agent_token_hash="fixture-hash",
                status="online",
                meta={},
            )
        )
        granted = _acquire(db, "agent-a")
        granted.origin = "thin_client"
        granted.resource_id = "client-1"
        lease_id = granted.id
        fence = granted.fencing_token
        db.commit()

    args = {
        "client_id": "client-1",
        "path": "worktrees/shared/src/guarded.txt",
        "lease_id": lease_id,
        "room_id": "room-a",
        "agent_id": "agent-a",
        "fencing_token": fence,
        "branch_name": "feature/agent-a",
        "base_commit": "a" * 40,
        "worktree_path": "worktrees/shared",
        "expected_sha256": "a" * 64,
        "content": "new",
    }
    remote_mutation = {"completed": False}

    async def request(
        _client_id: str,
        *,
        tool: str,
        arguments: dict[str, object],
        timeout_seconds: int,
    ) -> dict[str, object]:
        if tool == "file_state":
            return {"ok": True, "result": {"exists": True, "sha256": "a" * 64}}
        assert tool == "write_file"
        with Session(sqlite_lease_engine) as controller:
            released = agent_coordination_service.release_lease(
                controller,
                owner_subject="tenant-a",
                lease_id=lease_id,
                actor_agent_id="agent-a",
                fencing_token=fence,
            )
            assert released.status == "released"
        remote_mutation["completed"] = True
        return {
            "ok": True,
            "result": {
                "path": args["path"],
                "operation": "write",
                "bytes": 3,
                "bytes_before": 3,
                "bytes_after": 3,
                "before_sha256": "a" * 64,
                "after_sha256": "c" * 64,
            },
        }

    monkeypatch.setattr(writes.thin_client_manager, "request", request)
    ports, persist = write_ports()
    with Session(sqlite_lease_engine) as db:
        context = execution_context(tmp_path, db)
        context.user.subject = "tenant-a"
        context.settings.gateway_agent_allow_unverified_git_context = True
        with pytest.raises(HTTPException) as rejected:
            asyncio.run(
                writes.dispatch_thin_client_file_write(args, context, ports)
            )
        assert rejected.value.status_code == 409
        assert "unknown" in str(rejected.value.detail).lower()
        assert remote_mutation["completed"] is True
        persist.assert_not_called()


@pytest.fixture()
def sqlite_lease_engine(tmp_path: Path):
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'postflight-lease.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(
            CollaborationRoom(
                id="room-a",
                owner_subject="tenant-a",
                title="Remote postflight lease",
                status="active",
                policy={},
            )
        )
        db.flush()
        db.add(
            AgentInstance(
                id="agent-a",
                owner_subject="tenant-a",
                logical_agent_id="agent-a",
                instance_id="instance-a",
                display_name="Agent A",
                current_room_id="room-a",
                status="active",
                capabilities=[],
                labels={},
            )
        )
        db.commit()
    yield engine
    engine.dispose()
