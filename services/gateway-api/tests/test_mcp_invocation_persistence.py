from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from gateway_api import events, mcp_invocation_persistence as persistence
from gateway_api.database import Base
from gateway_api.models import AuditEvent, McpInvocation, OutboxEvent


def invocation(*, id: str = "invocation-1") -> McpInvocation:
    return McpInvocation(
        id=id,
        owner_subject="tenant-a",
        actor_subject="actor-a",
        server_id="server-a",
        tool_id="tool-a",
        revision_id="revision-a",
        schema_hash="a" * 64,
        action_class="read",
        arguments_redacted={"value": "safe"},
        arguments_sha256="b" * 64,
        idempotency_key="request-a",
    )


def payload(record: McpInvocation) -> dict[str, object]:
    return {
        "invocation_id": record.id,
        "server_id": record.server_id,
        "tool_id": record.tool_id,
        "revision_id": record.revision_id,
        "schema_hash": record.schema_hash,
        "action_class": record.action_class,
        "traceparent": "00-" + "a" * 32 + "-" + "b" * 16 + "-01",
        "correlation_id": "call-1",
    }


def test_lookup_remains_owner_and_idempotency_scoped() -> None:
    db = MagicMock()
    expected = invocation()
    db.query.return_value.filter.return_value.one_or_none.return_value = expected
    assert (
        persistence.existing_invocation(
            db, owner_subject="tenant-a", idempotency_key="request-a"
        )
        is expected
    )
    db.query.assert_called_once_with(McpInvocation)
    db.query.return_value.filter.return_value.one_or_none.assert_called_once()


def test_started_integrity_collision_rolls_back_and_recovers_existing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    record = invocation(id="new-attempt")
    original = invocation(id="original")
    db.commit.side_effect = IntegrityError("INSERT", {}, RuntimeError("duplicate"))
    db.query.return_value.filter.return_value.one_or_none.return_value = original
    emitted: list[dict[str, object]] = []
    monkeypatch.setattr(
        persistence,
        "emit_event",
        lambda *args, **kwargs: emitted.append(kwargs),
    )
    recovered = persistence.persist_invocation_started(
        db,
        record,
        actor_subject="actor-a",
        owner_subject="tenant-a",
        idempotency_key="request-a",
        payload=payload(record),
    )
    assert recovered is original
    db.add.assert_called_once_with(record)
    db.rollback.assert_called_once()
    assert emitted[0]["commit"] is False
    assert emitted[0]["owner_subject"] == "tenant-a"


def test_started_integrity_error_without_key_is_not_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    db.commit.side_effect = IntegrityError("INSERT", {}, RuntimeError("conflict"))
    monkeypatch.setattr(persistence, "emit_event", lambda *args, **kwargs: None)
    with pytest.raises(IntegrityError):
        persistence.persist_invocation_started(
            db,
            invocation(),
            actor_subject="actor-a",
            owner_subject="tenant-a",
            idempotency_key=None,
            payload=payload(invocation()),
        )
    db.rollback.assert_called_once()
    db.query.assert_not_called()


def test_audit_failure_prevents_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()

    def reject(*args: object, **kwargs: object) -> None:
        raise RuntimeError("outbox unavailable")

    monkeypatch.setattr(persistence, "emit_event", reject)
    with pytest.raises(RuntimeError, match="outbox unavailable"):
        persistence.persist_invocation_terminal(
            db,
            invocation(),
            event_type="gateway.mcp.invocation.failed.v1",
            actor_subject="actor-a",
            owner_subject="tenant-a",
            action="mcp.invocation.failed",
            payload={"error_code": "MCP_CALL_FAILED"},
            status="error",
        )
    db.commit.assert_not_called()


def test_invocation_audit_and_outbox_share_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        events,
        "get_settings",
        lambda: SimpleNamespace(
            gateway_outbox_enabled=True,
            gateway_outbox_max_attempts=3,
            gateway_nats_subject_prefix="gateway",
        ),
    )
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    record = invocation()
    with Session(engine) as db:
        assert (
            persistence.persist_invocation_started(
                db,
                record,
                actor_subject="actor-a",
                owner_subject="tenant-a",
                idempotency_key="request-a",
                payload=payload(record),
            )
            is None
        )
        assert db.scalar(select(func.count()).select_from(McpInvocation)) == 1
        assert db.scalar(select(func.count()).select_from(AuditEvent)) == 1
        assert db.scalar(select(func.count()).select_from(OutboxEvent)) == 1

        record.outcome = "succeeded"
        terminal_payload = {**payload(record), "outcome": "succeeded"}
        persistence.persist_invocation_terminal(
            db,
            record,
            event_type="gateway.mcp.invocation.completed.v1",
            actor_subject="actor-a",
            owner_subject="tenant-a",
            action="mcp.invocation.completed",
            payload=terminal_payload,
            status="success",
        )
        assert db.scalar(select(func.count()).select_from(AuditEvent)) == 2
        assert db.scalar(select(func.count()).select_from(OutboxEvent)) == 2
        assert db.scalar(select(McpInvocation.outcome)) == "succeeded"
        assert {
            event.event_type for event in db.scalars(select(OutboxEvent)).all()
        } == {
            "gateway.mcp.invocation.started.v1",
            "gateway.mcp.invocation.completed.v1",
        }
    engine.dispose()


def test_uncommitted_terminal_outbox_rolls_back_with_invocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        events,
        "get_settings",
        lambda: SimpleNamespace(
            gateway_outbox_enabled=True,
            gateway_outbox_max_attempts=2,
            gateway_nats_subject_prefix="gateway",
        ),
    )
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        record = invocation()
        persistence.persist_invocation_started(
            db,
            record,
            actor_subject="actor-a",
            owner_subject="tenant-a",
            idempotency_key="request-a",
            payload=payload(record),
        )
        record.outcome = "failed"
        events.emit_event(
            db,
            event_type="gateway.mcp.invocation.failed.v1",
            actor_subject="actor-a",
            owner_subject="tenant-a",
            action="mcp.invocation.failed",
            resource_type="mcp_invocation",
            resource_id=record.id,
            payload={"error_code": "TEST"},
            commit=False,
        )
        db.rollback()
        assert db.scalar(select(McpInvocation.outcome)) == "running"
        assert db.scalar(select(func.count()).select_from(AuditEvent)) == 1
        assert db.scalar(select(func.count()).select_from(OutboxEvent)) == 1
    engine.dispose()
