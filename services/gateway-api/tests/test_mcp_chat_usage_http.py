from __future__ import annotations

from datetime import UTC, datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient
from gateway_api.auth import get_current_user
from gateway_api.database import Base, get_db
from gateway_api.models import AgentToolCall, User
from gateway_api.routers.mcp_chat_usage import router
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


def test_http_analytics_is_owner_scoped(tmp_path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'http-analytics.sqlite'}")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        for owner, identifier, input_tokens in (
            ("alice", "a" * 64, 12),
            ("bob", "b" * 64, 500),
        ):
            db.add(
                AgentToolCall(
                    id=f"call-{owner}",
                    owner_subject=owner,
                    chat_session_ref=identifier,
                    tool_name="mcp_catalog_search",
                    arguments={},
                    status="success",
                    estimated_input_tokens=input_tokens,
                    estimated_output_tokens=3,
                    created_at=datetime(2026, 10, 18, tzinfo=UTC),
                )
            )
        db.commit()
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_current_user] = lambda: User(
            subject="alice", username="alice", roles=["gateway-user"]
        )
        app.dependency_overrides[get_db] = lambda: db
        with TestClient(app) as client:
            summary = client.get("/api/mcp-usage/summary")
            assert summary.status_code == 200
            assert summary.json()["total_tokens"] == 15
            assert summary.json()["attributed_calls"] == 1
            chats = client.get("/api/mcp-usage/chats")
            assert chats.status_code == 200
            assert [row["chat_session_ref"] for row in chats.json()["items"]] == ["a" * 64]
            tools = client.get(
                "/api/mcp-usage/tools", params={"chat_session_ref": "b" * 64}
            )
            assert tools.status_code == 200
            assert tools.json()["items"] == []
            assert client.get(
                "/api/mcp-usage/tools", params={"chat_session_ref": "invalid"}
            ).status_code == 422
            assert client.get(
                "/api/mcp-usage/chats", params={"limit": 999}
            ).status_code == 422
        app.dependency_overrides[get_current_user] = lambda: User(
            subject="alice", username="alice", roles=[]
        )
        with TestClient(app) as client:
            assert client.get("/api/mcp-usage/summary").status_code == 403
    finally:
        db.close()
        engine.dispose()
