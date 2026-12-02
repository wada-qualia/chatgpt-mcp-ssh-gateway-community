from __future__ import annotations

import hashlib
import hmac
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from ..auth import get_current_user
from ..database import get_db
from ..models import AgentToolCall, User
from ..policy import enforce

router = APIRouter(prefix="/api/mcp-usage", tags=["mcp-usage"])

_ESTIMATOR = "characters_divided_by_four_ceil_v1"


def session_ref_for_request(
    body: dict[str, Any],
    *,
    owner_subject: str,
    hmac_key: str,
) -> str | None:
    params = body.get("params")
    if not isinstance(params, dict):
        return None
    meta = params.get("_meta")
    if not isinstance(meta, dict):
        return None
    value = meta.get("openai/session")
    if not isinstance(value, str) or not 1 <= len(value) <= 512:
        return None
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return None
    secret = hmac_key.encode("utf-8")
    if len(secret) < 32:
        return None
    material = (
        b"gateway-mcp-chat-session-v1\x00"
        + owner_subject.encode("utf-8")
        + b"\x00"
        + value.encode("utf-8")
    )
    return hmac.new(secret, material, hashlib.sha256).hexdigest()


def _base_query(
    db: Session,
    owner_subject: str,
    since: datetime | None,
    until: datetime | None,
    session_ref: str | None = None,
):
    query = db.query(AgentToolCall).filter(
        AgentToolCall.owner_subject == owner_subject,
        AgentToolCall.estimated_input_tokens.is_not(None),
        AgentToolCall.estimated_output_tokens.is_not(None),
    )
    if since is not None:
        query = query.filter(AgentToolCall.created_at >= since)
    if until is not None:
        query = query.filter(AgentToolCall.created_at < until)
    if session_ref is not None:
        query = query.filter(AgentToolCall.chat_session_ref == session_ref)
    return query


def _numbers(row: Any) -> dict[str, int]:
    incoming = int(row.input_tokens or 0)
    outgoing = int(row.output_tokens or 0)
    return {
        "calls": int(row.calls or 0),
        "input_tokens": incoming,
        "output_tokens": outgoing,
        "total_tokens": incoming + outgoing,
        "errors": int(row.errors or 0),
    }


def _dimensions():
    return (
        func.count(AgentToolCall.id).label("calls"),
        func.coalesce(func.sum(AgentToolCall.estimated_input_tokens), 0).label("input_tokens"),
        func.coalesce(func.sum(AgentToolCall.estimated_output_tokens), 0).label("output_tokens"),
        func.coalesce(
            func.sum(case((AgentToolCall.status != "success", 1), else_=0)), 0
        ).label("errors"),
    )


def _metadata() -> dict[str, str]:
    return {
        "measurement_kind": "heuristic_estimate",
        "estimator_id": _ESTIMATOR,
        "scope": "gateway_mcp_tool_calls_only",
        "session_identity": "owner_scoped_hmac_sha256_of_openai_session",
    }


@router.get("/summary")
def usage_summary(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    since: datetime | None = None,
    until: datetime | None = None,
) -> dict[str, Any]:
    enforce(user, action="read")
    query = _base_query(db, user.subject, since, until)
    row = query.with_entities(
        *_dimensions(),
        func.coalesce(
            func.sum(case((AgentToolCall.chat_session_ref.is_not(None), 1), else_=0)),
            0,
        ).label("attributed_calls"),
    ).one()
    return {
        **_metadata(),
        **_numbers(row),
        "attributed_calls": int(row.attributed_calls or 0),
        "unattributed_calls": int(row.calls or 0) - int(row.attributed_calls or 0),
    }


@router.get("/chats")
def usage_chats(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    enforce(user, action="read")
    query = _base_query(db, user.subject, since, until)
    rows = (
        query.filter(AgentToolCall.chat_session_ref.is_not(None))
        .with_entities(
            AgentToolCall.chat_session_ref,
            *_dimensions(),
            func.min(AgentToolCall.created_at).label("first_seen_at"),
            func.max(AgentToolCall.created_at).label("last_seen_at"),
        )
        .group_by(AgentToolCall.chat_session_ref)
        .order_by(
            func.sum(AgentToolCall.estimated_input_tokens + AgentToolCall.estimated_output_tokens).desc(),
            AgentToolCall.chat_session_ref,
        )
        .limit(limit)
        .all()
    )
    return {
        **_metadata(),
        "items": [
            {
                "chat_session_ref": row.chat_session_ref,
                **_numbers(row),
                "first_seen_at": row.first_seen_at.isoformat(),
                "last_seen_at": row.last_seen_at.isoformat(),
            }
            for row in rows
        ],
    }


@router.get("/tools")
def usage_tools(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    since: datetime | None = None,
    until: datetime | None = None,
    chat_session_ref: str | None = Query(default=None, pattern="^[0-9a-f]{64}$"),
    limit: int = Query(default=100, ge=1, le=200),
) -> dict[str, Any]:
    enforce(user, action="read")
    query = _base_query(db, user.subject, since, until, chat_session_ref)
    rows = (
        query.with_entities(AgentToolCall.tool_name, *_dimensions())
        .group_by(AgentToolCall.tool_name)
        .order_by(func.sum(AgentToolCall.estimated_input_tokens + AgentToolCall.estimated_output_tokens).desc(), AgentToolCall.tool_name)
        .limit(limit)
        .all()
    )
    return {
        **_metadata(),
        "items": [{"tool_name": row.tool_name, **_numbers(row)} for row in rows],
    }


@router.get("/daily")
def usage_daily(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    since: datetime | None = None,
    until: datetime | None = None,
    chat_session_ref: str | None = Query(default=None, pattern="^[0-9a-f]{64}$"),
    limit: int = Query(default=90, ge=1, le=366),
) -> dict[str, Any]:
    enforce(user, action="read")
    query = _base_query(db, user.subject, since, until, chat_session_ref)
    day = func.date(AgentToolCall.created_at)
    rows = (
        query.with_entities(day.label("day"), *_dimensions())
        .group_by(day)
        .order_by(day.desc())
        .limit(limit)
        .all()
    )
    return {
        **_metadata(),
        "items": [{"day": str(row.day), **_numbers(row)} for row in rows],
    }
