from __future__ import annotations

from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .events import emit_event
from .models import McpInvocation


def existing_invocation(
    db: Session, *, owner_subject: str, idempotency_key: str
) -> McpInvocation | None:
    return (
        db.query(McpInvocation)
        .filter(
            McpInvocation.owner_subject == owner_subject,
            McpInvocation.idempotency_key == idempotency_key,
        )
        .one_or_none()
    )


def persist_invocation_started(
    db: Session,
    invocation: McpInvocation,
    *,
    actor_subject: str,
    owner_subject: str,
    idempotency_key: str | None,
    payload: dict[str, Any],
) -> McpInvocation | None:
    db.add(invocation)
    emit_event(
        db,
        event_type="gateway.mcp.invocation.started.v1",
        actor_subject=actor_subject,
        owner_subject=owner_subject,
        action="mcp.invocation.started",
        resource_type="mcp_invocation",
        resource_id=invocation.id,
        payload=payload,
        commit=False,
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if idempotency_key:
            existing = existing_invocation(
                db,
                owner_subject=owner_subject,
                idempotency_key=idempotency_key,
            )
            if existing is not None:
                return existing
        raise
    return None


def persist_invocation_terminal(
    db: Session,
    invocation: McpInvocation,
    *,
    event_type: str,
    actor_subject: str,
    owner_subject: str,
    action: str,
    payload: dict[str, Any],
    status: str,
) -> None:
    emit_event(
        db,
        event_type=event_type,
        actor_subject=actor_subject,
        owner_subject=owner_subject,
        action=action,
        resource_type="mcp_invocation",
        resource_id=invocation.id,
        payload=payload,
        status=status,
        commit=False,
    )
    db.commit()
