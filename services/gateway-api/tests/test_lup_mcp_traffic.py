from __future__ import annotations

import asyncio
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from gateway_api.config import Settings
from gateway_api.database import Base
from gateway_api.mcp_traffic import (
    McpTrafficAccountingService,
    PublishedTraffic,
    estimate_tokens,
    traffic_identifiers,
)
from gateway_api.models import AgentToolCall
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker


class RecordingPublisher:
    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.calls: list[dict[str, object]] = []

    def publish(self, **kwargs: object) -> PublishedTraffic:
        self.calls.append(dict(kwargs))
        if self.failures:
            self.failures -= 1
            raise ConnectionError("sensitive upstream detail must not be persisted")
        return PublishedTraffic(
            receipt_status="accepted",
            accepted_at=datetime(2026, 7, 27, 20, 0, tzinfo=UTC),
        )


def database_session(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'traffic.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, expire_on_commit=False)()


def tool_call(db, *, call_id: str = "10000000-0000-4000-8000-000000000001"):
    call = AgentToolCall(
        id=call_id,
        owner_subject="user-42",
        tool_name="ssh_device_run_command",
        arguments={"command": "[redacted at monitoring boundary]"},
        status="success",
        created_at=datetime(2026, 7, 27, 19, 59, tzinfo=UTC),
        completed_at=datetime(2026, 7, 27, 20, 0, tzinfo=UTC),
    )
    db.add(call)
    db.commit()
    return call


@pytest.mark.parametrize(
    ("characters", "tokens"),
    [(0, 0), (1, 1), (4, 1), (5, 2), (8, 2), (9, 3)],
)
def test_character_estimator_rounds_up(characters: int, tokens: int) -> None:
    assert estimate_tokens(characters) == tokens


def test_character_estimator_uses_unicode_code_points() -> None:
    value = "Привет 👋"
    assert estimate_tokens(len(value)) == (len(value) + 3) // 4
    with pytest.raises(ValueError):
        estimate_tokens(-1)
    with pytest.raises(TypeError):
        estimate_tokens(True)


def test_identifiers_are_deterministic_and_principal_scoped() -> None:
    first = traffic_identifiers("user-a", "call-1")
    assert first == traffic_identifiers("user-a", "call-1")
    assert first != traffic_identifiers("user-b", "call-1")
    assert len(set(first)) == 4


def test_exchange_persists_only_bounded_traffic_metadata(tmp_path) -> None:
    engine, db = database_session(tmp_path)
    publisher = RecordingPublisher()
    settings = Settings(
        gateway_lup_mcp_traffic_enabled=True,
        gateway_lup_mcp_traffic_flush_limit=10,
    )
    service = McpTrafficAccountingService(settings, publisher=publisher)
    call = tool_call(db)

    asyncio.run(
        service.record_exchange(
            db,
            call=call,
            request_characters=5,
            response_characters=9,
        )
    )

    current = db.get(AgentToolCall, call.id)
    assert current is not None
    assert current.request_characters == 5
    assert current.response_characters == 9
    assert current.estimated_input_tokens == 2
    assert current.estimated_output_tokens == 3
    assert current.traffic_delivery_status == "pending"
    assert current.traffic_attempt_count == 0
    assert current.traffic_receipt_status is None
    assert current.traffic_last_error_code is None
    assert publisher.calls == []
    delivered = asyncio.run(service.flush_pending(db))
    assert delivered == 1
    db.refresh(current)
    assert current.traffic_delivery_status == "delivered"
    assert current.traffic_attempt_count == 1
    assert current.traffic_receipt_status == "accepted"
    columns = {item["name"] for item in inspect(engine).get_columns("agent_tool_calls")}
    assert (
        not {
            "request_payload",
            "response_payload",
            "raw_request",
            "raw_response",
            "principal_token",
        }
        & columns
    )


def test_failed_delivery_remains_pending_and_retries_without_secret_leakage(
    tmp_path,
) -> None:
    _, db = database_session(tmp_path)
    publisher = RecordingPublisher(failures=1)
    settings = Settings(
        gateway_lup_mcp_traffic_enabled=True,
        gateway_lup_mcp_traffic_flush_limit=10,
    )
    service = McpTrafficAccountingService(settings, publisher=publisher)
    call = tool_call(db)

    asyncio.run(
        service.record_exchange(
            db,
            call=call,
            request_characters=20,
            response_characters=40,
        )
    )
    current = db.get(AgentToolCall, call.id)
    assert current is not None
    assert current.traffic_delivery_status == "pending"
    assert current.traffic_attempt_count == 0
    assert current.traffic_last_error_code is None
    assert publisher.calls == []

    delivered = asyncio.run(service.flush_pending(db, owner_subject="user-42"))
    assert delivered == 0
    db.refresh(current)
    assert current.traffic_delivery_status == "pending"
    assert current.traffic_attempt_count == 1
    assert current.traffic_last_error_code == "ConnectionError"
    assert "sensitive" not in (current.traffic_last_error_code or "")
    assert current.traffic_last_attempt_at is not None
    assert current.traffic_next_attempt_at is not None

    # The retry is scheduled rather than retried by the next arbitrary flush.
    assert asyncio.run(service.flush_pending(db, owner_subject="user-42")) == 0
    assert len(publisher.calls) == 1
    current.traffic_next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
    db.commit()

    delivered = asyncio.run(
        service.flush_pending(
            db,
            owner_subject="user-42",
        )
    )
    assert delivered == 1
    db.refresh(current)
    assert current.traffic_delivery_status == "delivered"
    assert current.traffic_attempt_count == 2
    assert current.traffic_last_error_code is None
    assert len(publisher.calls) == 2


def test_failed_delivery_dead_letters_after_bounded_attempts(tmp_path) -> None:
    _, db = database_session(tmp_path)
    publisher = RecordingPublisher(failures=2)
    service = McpTrafficAccountingService(
        Settings(
            gateway_lup_mcp_traffic_enabled=True,
            gateway_lup_mcp_traffic_queue_max_attempts=2,
            gateway_lup_mcp_traffic_retry_base_seconds=0.01,
        ),
        publisher=publisher,
    )
    call = tool_call(db)
    asyncio.run(
        service.record_exchange(
            db,
            call=call,
            request_characters=4,
            response_characters=4,
        )
    )

    assert asyncio.run(service.flush_pending(db)) == 0
    current = db.get(AgentToolCall, call.id)
    assert current is not None
    current.traffic_next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
    db.commit()
    assert asyncio.run(service.flush_pending(db)) == 0
    db.refresh(current)

    assert current.traffic_delivery_status == "dead_letter"
    assert current.traffic_attempt_count == 2
    assert current.traffic_next_attempt_at is None
    assert asyncio.run(service.flush_pending(db)) == 0
    assert len(publisher.calls) == 2


def test_delivery_concurrency_is_bounded(tmp_path) -> None:
    _, db = database_session(tmp_path)

    class ConcurrentPublisher:
        def __init__(self) -> None:
            self.active = 0
            self.maximum = 0
            self.lock = threading.Lock()

        def publish(self, **_kwargs: object) -> PublishedTraffic:
            with self.lock:
                self.active += 1
                self.maximum = max(self.maximum, self.active)
            time.sleep(0.03)
            with self.lock:
                self.active -= 1
            return PublishedTraffic(receipt_status="accepted", accepted_at=None)

    publisher = ConcurrentPublisher()
    service = McpTrafficAccountingService(
        Settings(
            gateway_lup_mcp_traffic_enabled=True,
            gateway_lup_mcp_traffic_flush_limit=10,
            gateway_lup_mcp_traffic_delivery_concurrency=2,
        ),
        publisher=publisher,
    )
    for sequence in range(6):
        call = tool_call(
            db,
            call_id=f"10000000-0000-4000-8000-{sequence + 1:012d}",
        )
        asyncio.run(
            service.record_exchange(
                db,
                call=call,
                request_characters=4,
                response_characters=4,
            )
        )

    assert asyncio.run(service.flush_pending(db)) == 6
    assert publisher.maximum == 2


def test_hung_publisher_is_never_entered_from_record_exchange(tmp_path) -> None:
    _, db = database_session(tmp_path)

    class HungPublisher:
        def __init__(self) -> None:
            self.called = False

        def publish(self, **_kwargs: object) -> PublishedTraffic:
            self.called = True
            raise AssertionError("publisher must only run in the background drain")

    publisher = HungPublisher()
    service = McpTrafficAccountingService(
        Settings(gateway_lup_mcp_traffic_enabled=True),
        publisher=publisher,
    )
    call = tool_call(db)

    asyncio.run(
        service.record_exchange(
            db,
            call=call,
            request_characters=10,
            response_characters=20,
        )
    )

    current = db.get(AgentToolCall, call.id)
    assert current is not None
    assert current.traffic_delivery_status == "pending"
    assert current.traffic_attempt_count == 0
    assert publisher.called is False


def test_mcp_request_path_never_flushes_traffic_outbox() -> None:
    source = (
        Path(__file__).resolve().parents[1]
        / "gateway_api"
        / "routers"
        / "mcp.py"
    ).read_text(encoding="utf-8")

    assert ".mcp_traffic.flush_pending" not in source


def test_disabled_feature_records_measurement_without_delivery(tmp_path) -> None:
    _, db = database_session(tmp_path)
    publisher = RecordingPublisher()
    service = McpTrafficAccountingService(
        Settings(gateway_lup_mcp_traffic_enabled=False),
        publisher=publisher,
    )
    call = tool_call(db)
    asyncio.run(
        service.record_exchange(
            db,
            call=call,
            request_characters=4,
            response_characters=4,
        )
    )
    current = db.get(AgentToolCall, call.id)
    assert current is not None
    assert current.traffic_delivery_status == "disabled"
    assert current.estimated_input_tokens == 1
    assert current.estimated_output_tokens == 1
    assert publisher.calls == []


def test_runtime_periodic_drain_retries_without_request_context(tmp_path) -> None:
    from gateway_api.runtime import GatewayRuntime

    _, db = database_session(tmp_path)
    factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    settings = Settings(
        gateway_lup_mcp_traffic_enabled=True,
        gateway_lup_mcp_traffic_flush_interval_seconds=1.0,
        gateway_broker_backend="disabled",
        gateway_outbox_enabled=False,
    )
    runtime = GatewayRuntime(settings=settings, session_factory=factory)

    class OneShotDrain:
        def __init__(self) -> None:
            self.calls = 0

        async def flush_pending(self, _db, *, owner_subject=None) -> int:
            assert owner_subject is None
            self.calls += 1
            runtime._stopping.set()
            return 0

    drain = OneShotDrain()
    runtime.mcp_traffic = drain
    asyncio.run(runtime._drain_mcp_traffic())
    assert drain.calls == 1


def test_gateway_principal_provider_uses_client_credentials_and_caches(
    monkeypatch,
) -> None:
    from gateway_api import mcp_traffic

    requests: list[tuple[str, dict[str, str]]] = []

    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {"access_token": "principal-token", "expires_in": 600}

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            assert kwargs["timeout"] == 5.0

        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def post(self, url: str, *, data: dict[str, str]):
            requests.append((url, data))
            return FakeResponse()

    monkeypatch.setattr(mcp_traffic.httpx, "Client", FakeClient)
    settings = Settings(
        keycloak_issuer="https://keycloak.example/realms/chatgpt-mcp",
        keycloak_client_id="chatgpt-mcp-gateway",
        keycloak_client_secret="principal-secret",
        gateway_lup_timeout_seconds=5.0,
    )
    provider = mcp_traffic.GatewayPrincipalCredentialsProvider(settings)

    assert repr(provider) == "GatewayPrincipalCredentialsProvider(<redacted>)"
    assert provider.get_token() == "principal-token"
    assert provider.get_token() == "principal-token"
    assert requests == [
        (
            "https://keycloak.example/realms/chatgpt-mcp/protocol/openid-connect/token",
            {
                "grant_type": "client_credentials",
                "client_id": "chatgpt-mcp-gateway",
                "client_secret": "principal-secret",
                "scope": "usage:write",
            },
        )
    ]
