from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from gateway_api.config import Settings
from gateway_api.database import Base
from gateway_api.mcp_traffic import McpTrafficAccountingService
from gateway_api.models import AgentToolCall, User
from gateway_api.routers.mcp_chat_usage import (
    session_ref_for_request,
    usage_chats,
    usage_daily,
    usage_summary,
    usage_tools,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


def _session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'chat-usage.sqlite'}")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    return engine, db


def _user(subject: str) -> User:
    return User(subject=subject, username=subject, roles=["gateway-user"])


def _call(
    db,
    *,
    call_id: str,
    owner: str,
    session: str | None,
    tool: str = "ssh_device_run_command",
    status: str = "success",
    input_tokens: int = 10,
    output_tokens: int = 20,
    day: int = 18,
) -> None:
    db.add(
        AgentToolCall(
            id=call_id,
            owner_subject=owner,
            chat_session_ref=session,
            tool_name=tool,
            arguments={},
            status=status,
            request_characters=input_tokens * 4,
            response_characters=output_tokens * 4,
            estimated_input_tokens=input_tokens,
            estimated_output_tokens=output_tokens,
            created_at=datetime(2026, 10, day, 12, tzinfo=UTC),
            completed_at=datetime(2026, 10, day, 12, tzinfo=UTC) + timedelta(seconds=2),
        )
    )
    db.commit()


def test_session_reference_is_hmac_scoped_and_never_raw() -> None:
    body = {"params": {"_meta": {"openai/session": "private-conversation-id"}}}
    key = "k" * 64
    first = session_ref_for_request(body, owner_subject="alice", hmac_key=key)
    assert first is not None and len(first) == 64
    assert "private" not in first
    assert first == session_ref_for_request(body, owner_subject="alice", hmac_key=key)
    assert first != session_ref_for_request(body, owner_subject="bob", hmac_key=key)
    assert session_ref_for_request(body, owner_subject="alice", hmac_key="") is None
    assert session_ref_for_request({"params": {}}, owner_subject="alice", hmac_key=key) is None


@pytest.mark.parametrize(
    "value",
    [None, 12, "", "a" * 513, "injected\nheader", {"session": "x"}],
)
def test_invalid_session_metadata_is_not_recorded(value) -> None:
    assert (
        session_ref_for_request(
            {"params": {"_meta": {"openai/session": value}}},
            owner_subject="alice",
            hmac_key="k" * 64,
        )
        is None
    )


def test_tenant_isolation_and_aggregation(tmp_path) -> None:
    engine, db = _session(tmp_path)
    first = "a" * 64
    second = "b" * 64
    try:
        _call(db, call_id="a1", owner="alice", session=first)
        _call(db, call_id="a2", owner="alice", session=first, tool="mcp_catalog_search", input_tokens=5, output_tokens=7, day=17)
        _call(db, call_id="a3", owner="alice", session=second, input_tokens=11, output_tokens=4, status="error")
        _call(db, call_id="a4", owner="alice", session=None, input_tokens=1, output_tokens=2)
        _call(db, call_id="b1", owner="bob", session=first, input_tokens=900, output_tokens=900)
        alice = _user("alice")
        summary = usage_summary(user=alice, db=db)
        assert summary["calls"] == 4
        assert summary["attributed_calls"] == 3
        assert summary["unattributed_calls"] == 1
        assert summary["total_tokens"] == 60
        assert summary["errors"] == 1
        chats = usage_chats(user=alice, db=db, limit=50)["items"]
        assert len(chats) == 2
        assert chats[0]["chat_session_ref"] == first
        assert chats[0]["total_tokens"] == 42
        assert chats[1]["total_tokens"] == 15
        tools = usage_tools(user=alice, db=db, chat_session_ref=first, limit=50)["items"]
        assert {item["tool_name"] for item in tools} == {"ssh_device_run_command", "mcp_catalog_search"}
        assert sum(item["total_tokens"] for item in tools) == 42
        daily = usage_daily(user=alice, db=db, chat_session_ref=first, limit=90)["items"]
        assert [item["day"] for item in daily] == ["2026-10-18", "2026-10-17"]
        assert usage_summary(user=_user("bob"), db=db)["total_tokens"] == 1800
        assert usage_chats(user=_user("charlie"), db=db, limit=50)["items"] == []
        with pytest.raises(HTTPException) as error:
            usage_summary(user=_user("alice-no-access").__class__(subject="alice-no-access", username="x", roles=[]), db=db)
        assert error.value.status_code == 403
    finally:
        db.close()
        engine.dispose()


def test_record_exchange_persists_attribution_without_publishing(tmp_path) -> None:
    engine, db = _session(tmp_path)
    try:
        _call(db, call_id="event", owner="alice", session=None)
        call = db.get(AgentToolCall, "event")
        service = McpTrafficAccountingService(Settings(gateway_lup_mcp_traffic_enabled=False))
        asyncio.run(
            service.record_exchange(
                db,
                call=call,
                request_characters=17,
                response_characters=21,
                chat_session_ref="c" * 64,
            )
        )
        db.refresh(call)
        assert call.chat_session_ref == "c" * 64
        assert call.estimated_input_tokens == 5
        assert call.estimated_output_tokens == 6
        assert call.traffic_delivery_status == "disabled"
    finally:
        db.close()
        engine.dispose()
