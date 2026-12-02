from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from gateway_api.agent_coordination import AgentCoordinationService


def _lease() -> SimpleNamespace:
    return SimpleNamespace(
        id="lease-a",
        status="active",
        room_id="room-a",
        holder_agent_id="agent-a",
        fencing_token=1,
        branch_name="feature/security",
        worktree_path="project",
        base_commit="a" * 40,
        expected_head="b" * 40,
    )


def _context() -> dict[str, Any]:
    return {
        "lease_id": "lease-a",
        "room_id": "room-a",
        "agent_id": "agent-a",
        "fencing_token": 1,
        "branch_name": "feature/security",
        "worktree_path": "project",
        "base_commit": "a" * 40,
        "expected_absent": True,
    }


def _validate(
    monkeypatch: pytest.MonkeyPatch,
    *,
    data: dict[str, Any],
    reserved: bool = True,
):
    service = AgentCoordinationService()
    monkeypatch.setattr(
        service,
        "covering_leases",
        lambda *_args, **_kwargs: [_lease()] if reserved else [],
    )
    return service.validate_write_context(
        object(),
        owner_subject="tenant-a",
        origin="server",
        resource_id=None,
        path="project/src/file.py",
        data=data,
    )


@pytest.mark.parametrize("token", [0, -1, True, "1", 1.5, 2**63])
def test_invalid_fencing_tokens_are_rejected_without_clamping(
    monkeypatch: pytest.MonkeyPatch, token: object
) -> None:
    data = _context()
    data["fencing_token"] = token
    with pytest.raises(HTTPException) as error:
        _validate(monkeypatch, data=data)
    assert error.value.status_code in {400, 409}


@pytest.mark.parametrize("value", ["false", "true", 1, 0, [], None])
def test_non_boolean_expected_absent_cannot_change_write_precondition(
    monkeypatch: pytest.MonkeyPatch, value: object
) -> None:
    data = _context()
    data["expected_absent"] = value
    with pytest.raises(HTTPException) as error:
        _validate(monkeypatch, data=data)
    assert error.value.status_code == 400


@pytest.mark.parametrize("guard", [["lease-a"], {"lease": "a"}])
def test_non_scalar_guards_without_active_lease_get_conflict_not_exception(
    monkeypatch: pytest.MonkeyPatch, guard: object
) -> None:
    data = {"lease_id": guard}
    with pytest.raises(HTTPException) as error:
        _validate(monkeypatch, data=data, reserved=False)
    assert error.value.status_code == 409


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("lease_id", "lease-b"),
        ("agent_id", "agent-b"),
        ("room_id", "room-b"),
        ("fencing_token", 2),
        ("branch_name", "feature/other"),
        ("worktree_path", "outside"),
        ("base_commit", "c" * 40),
    ],
)
def test_stale_or_foreign_lease_binding_rejected(
    monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    data = _context()
    data[field] = value
    with pytest.raises(HTTPException) as error:
        _validate(monkeypatch, data=data)
    assert error.value.status_code == 409


def test_matching_lease_with_exact_create_precondition_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _validate(monkeypatch, data=_context())
    assert result is not None
    assert result.fencing_token == 1
    assert result.expected_absent is True
    assert result.expected_sha256 is None


def test_matching_lease_with_exact_sha_precondition_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _context()
    data["expected_sha256"] = "d" * 64
    data["expected_absent"] = False
    result = _validate(monkeypatch, data=data)
    assert result is not None
    assert result.expected_sha256 == "d" * 64
    assert result.expected_absent is False


@pytest.mark.parametrize("token", [0, -1, True, "1", 1.5, 2**63])
def test_handoff_refuses_non_exact_fence_before_accessing_changes(
    monkeypatch: pytest.MonkeyPatch, token: object
) -> None:
    service = AgentCoordinationService()
    monkeypatch.setattr(service, "_room", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        service,
        "_agent",
        lambda *_args, **_kwargs: SimpleNamespace(room_id="room-a"),
    )
    monkeypatch.setattr(
        service, "_require_agent_in_room", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(service, "_lease", lambda *_args, **_kwargs: _lease())

    def reject_change_access(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("Invalid fencing token reached handoff change access")

    monkeypatch.setattr(service, "_changes", reject_change_access)
    data = {
        "room_id": "room-a",
        "source_agent_id": "agent-a",
        "target_agent_id": "agent-b",
        "lease_id": "lease-a",
        "expected_fencing_token": token,
        "required_change_ids": [],
    }
    with pytest.raises(HTTPException) as error:
        service.create_handoff(object(), owner_subject="tenant-a", data=data)
    assert error.value.status_code in {400, 409}
