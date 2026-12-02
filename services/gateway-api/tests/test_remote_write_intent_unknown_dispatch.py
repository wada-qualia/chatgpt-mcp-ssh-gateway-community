from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from gateway_api import mcp_file_write_dispatch as writes
from test_mcp_file_write_dispatch import execution_context, write_lease, write_ports
from test_remote_write_authorization_broker import ActiveFence


def test_invalid_v1_receipt_is_recorded_unknown_and_never_provenance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = MagicMock()
    db.get.return_value = SimpleNamespace(id="client-a", owner_subject="owner-1")
    monkeypatch.setattr(
        writes.agent_coordination_service,
        "validate_write_context",
        MagicMock(return_value=write_lease(expected_sha256="a" * 64)),
    )
    monkeypatch.setattr(
        writes.thin_client_manager,
        "supports_remote_write_authorization",
        lambda _client_id: True,
    )
    prepare = MagicMock()
    confirm = MagicMock()
    unknown = MagicMock()
    monkeypatch.setattr(writes, "prepare_intent", prepare)
    monkeypatch.setattr(writes, "confirm_intent", confirm)
    monkeypatch.setattr(writes, "mark_unknown", unknown)
    fence = ActiveFence()

    async def request(client_id, *, tool, arguments, timeout_seconds, authorization_context=None, prepare_write_intent=None):
        if tool == "file_state":
            return {"ok": True, "result": {"exists": True, "sha256": "a" * 64}}
        prepare_write_intent("request-invalid", "connection-a", "b" * 64)
        return {
            "ok": True,
            "_gateway_write_fence": fence,
            "result": {
                "path": "src/a.txt",
                "operation": "write",
                "before_sha256": "f" * 64,
                "after_sha256": "c" * 64,
            },
        }

    monkeypatch.setattr(writes.thin_client_manager, "request", request)
    ports, persist = write_ports()
    context = execution_context(tmp_path, db)
    context.settings.gateway_agent_allow_unverified_git_context = True
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            writes.dispatch_thin_client_file_write(
                {"client_id": "client-a", "path": "src/a.txt", "content": "new", "lease_id": "lease-1", "fencing_token": 7, "expected_sha256": "a" * 64},
                context,
                ports,
            )
        )
    assert error.value.status_code == 409
    prepare.assert_called_once()
    persist.assert_not_called()
    confirm.assert_not_called()
    db.rollback.assert_called()
    assert unknown.call_args.kwargs["request_id"] == "request-invalid"
    assert unknown.call_args.kwargs["reason_code"] == "write_result_missing"
    assert not fence.is_active()


def test_v1_cannot_report_success_without_durable_preparation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db = MagicMock()
    db.get.return_value = SimpleNamespace(id="client-a", owner_subject="owner-1")
    monkeypatch.setattr(writes.agent_coordination_service, "validate_write_context", MagicMock(return_value=write_lease(expected_sha256="a" * 64)))
    monkeypatch.setattr(writes.thin_client_manager, "supports_remote_write_authorization", lambda _client_id: True)
    monkeypatch.setattr(writes, "prepare_intent", MagicMock())
    confirm = MagicMock()
    monkeypatch.setattr(writes, "confirm_intent", confirm)
    fence = ActiveFence()

    async def request(client_id, *, tool, arguments, timeout_seconds, authorization_context=None, prepare_write_intent=None):
        if tool == "file_state":
            return {"ok": True, "result": {"exists": True, "sha256": "a" * 64}}
        assert prepare_write_intent is not None
        return {"ok": True, "_gateway_write_fence": fence, "result": {"path": "src/a.txt", "before_sha256": "a" * 64, "after_sha256": "c" * 64}}

    monkeypatch.setattr(writes.thin_client_manager, "request", request)
    ports, persist = write_ports()
    context = execution_context(tmp_path, db)
    context.settings.gateway_agent_allow_unverified_git_context = True
    with pytest.raises(HTTPException) as error:
        asyncio.run(writes.dispatch_thin_client_file_write({"client_id": "client-a", "path": "src/a.txt", "content": "new", "lease_id": "lease-1", "fencing_token": 7, "expected_sha256": "a" * 64}, context, ports))
    assert error.value.status_code == 409
    persist.assert_not_called()
    confirm.assert_not_called()
    assert not fence.is_active()
