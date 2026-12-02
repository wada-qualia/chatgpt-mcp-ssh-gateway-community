from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid5

import pytest
from fastapi.testclient import TestClient
from gateway_api.usage_accounting import PublishedTaskStart
from gateway_api.usage_tool_lifecycle import (
    PublishedLifecycleEvent,
    SdkToolLifecyclePublisher,
)
from sqlalchemy import inspect


class FakeStartPublisher:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def publish_start(self, **kwargs: object) -> PublishedTaskStart:
        self.calls.append(dict(kwargs))
        event_id = kwargs["event_id"]
        correlation_id = kwargs["correlation_id"]
        assert isinstance(event_id, UUID)
        assert isinstance(correlation_id, UUID)
        return PublishedTaskStart(
            receipt_status="accepted",
            receipt_id=str(uuid5(event_id, "receipt")),
            accepted_at=datetime.now(UTC),
            broker_provider="test-broker",
            stream_sequence=11,
            receipt_correlation_id=str(correlation_id),
            project_attribution_status="attributed",
            project_attribution_source="explicit",
            project_atlas_project_key="urn:atlas:catalog:entity:products/chatgpt-mcp-ssh-gateway",
            project_atlas_entity_id="atlas:test:gateway",
            project_git_commit="41524cba60e6b41f9cf255e2b795047756c0ae0d",
            project_git_branch="prod",
        )


class FakeToolPublisher:
    def __init__(self) -> None:
        self.observations: list[dict[str, object]] = []
        self.seals: list[dict[str, object]] = []

    @staticmethod
    def _event(kwargs: dict[str, object]) -> PublishedLifecycleEvent:
        event_id = kwargs["event_id"]
        task = kwargs["task"]
        assert isinstance(event_id, UUID)
        return PublishedLifecycleEvent(
            receipt_status="accepted",
            receipt_id=str(uuid5(event_id, "receipt")),
            accepted_at=datetime.now(UTC),
            broker_provider="test-broker",
            stream_sequence=23,
            receipt_correlation_id=task.correlation_id,
        )

    def publish_observation(self, **kwargs: object) -> PublishedLifecycleEvent:
        values = dict(kwargs)
        self.observations.append(values)
        return self._event(values)

    def publish_seal(self, **kwargs: object) -> PublishedLifecycleEvent:
        values = dict(kwargs)
        self.seals.append(values)
        return self._event(values)


@pytest.fixture()
def lifecycle_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TestClient, FakeStartPublisher, FakeToolPublisher]:
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'gateway.db'}")
    monkeypatch.setenv("GATEWAY_SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("GATEWAY_JWT_SECRET", "test-jwt-secret")
    monkeypatch.setenv("GATEWAY_DEV_AUTH", "true")
    monkeypatch.setenv("GATEWAY_DOCKER_ENABLED", "false")
    monkeypatch.setenv("GATEWAY_LUP_ENABLED", "true")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://testserver")
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path / "workspace"))

    from gateway_api import config, database

    config.get_settings.cache_clear()
    settings = config.get_settings()
    database.engine.dispose()
    database.engine = database.create_engine(
        settings.database_url,
        pool_pre_ping=True,
        **database._engine_args(settings.database_url),
    )
    database.SessionLocal.configure(bind=database.engine)

    from gateway_api.main import create_app
    from gateway_api.schema_migrations import run_schema_migrations

    run_schema_migrations(database.engine)
    app = create_app()
    start_publisher = FakeStartPublisher()
    tool_publisher = FakeToolPublisher()
    app.state.gateway_runtime.usage_accounting.publisher = start_publisher
    app.state.gateway_runtime.usage_tool_lifecycle.publisher = tool_publisher
    with TestClient(app) as client:
        yield client, start_publisher, tool_publisher


_HEADERS = {"Authorization": "Bearer ephemeral-principal-token"}


def _start(
    client: TestClient,
    *,
    source_message_id: str = "msg-001",
    session_id: str = "session-001",
):
    return client.post(
        "/api/host/usage/tasks/start",
        headers=_HEADERS,
        json={
            "source_message_id": source_message_id,
            "session_id": session_id,
            "trace_id": "0123456789abcdef0123456789abcdef",
        },
    )


def _tool_call(
    client: TestClient,
    *,
    source_message_id: str = "msg-001",
    session_id: str = "session-001",
    callback_id: str = "callback-001",
    tool_call_id: str = "tool-call-001",
    usage: dict[str, object] | None = None,
    extra: dict[str, object] | None = None,
):
    body: dict[str, object] = {
        "source_message_id": source_message_id,
        "session_id": session_id,
        "callback_id": callback_id,
        "tool_call_id": tool_call_id,
        "command_session_id": "command-session-001",
        "request_id": "request-001",
        "occurred_at": "2026-07-23T16:00:00Z",
    }
    if usage is not None:
        body["usage"] = usage
    if extra is not None:
        body.update(extra)
    return client.post(
        "/api/host/usage/tasks/tool-calls",
        headers=_HEADERS,
        json=body,
    )


def _exact_usage() -> dict[str, object]:
    return {
        "model": {
            "provider": "openai",
            "requested_model": "gpt-5.6-thinking",
            "resolved_model": "gpt-5.6-thinking-2026-07-01",
        },
        "tokens": {
            "input_tokens": 120,
            "output_tokens": 18,
            "provider_total_tokens": 138,
        },
        "measurement_kind": "provider_exact",
        "covered_categories": ["input", "output", "provider_total"],
    }


def _seal(
    client: TestClient,
    *,
    source_message_id: str = "msg-001",
    session_id: str = "session-001",
    sealed_at: str | None = "2026-07-23T16:05:00Z",
):
    body: dict[str, object] = {
        "source_message_id": source_message_id,
        "session_id": session_id,
    }
    if sealed_at is not None:
        body["sealed_at"] = sealed_at
    return client.post(
        "/api/host/usage/tasks/tool-phase/seal",
        headers=_HEADERS,
        json=body,
    )


def test_correlation_only_callback_is_durable_and_idempotent(
    lifecycle_client: tuple[TestClient, FakeStartPublisher, FakeToolPublisher],
) -> None:
    client, _, publisher = lifecycle_client
    assert _start(client).status_code == 201

    first = _tool_call(client)
    assert first.status_code == 201
    first_body = first.json()
    assert first_body["created"] is True
    assert first_body["observation_published"] is False
    assert first_body["receipt_status"] is None

    second = _tool_call(client)
    assert second.status_code == 200
    second_body = second.json()
    assert second_body["created"] is False
    assert second_body["callback_event_id"] == first_body["callback_event_id"]
    assert publisher.observations == []


def test_exact_usage_is_published_once_and_chained_to_start(
    lifecycle_client: tuple[TestClient, FakeStartPublisher, FakeToolPublisher],
) -> None:
    client, _, publisher = lifecycle_client
    start = _start(client)
    assert start.status_code == 201

    first = _tool_call(client, usage=_exact_usage())
    assert first.status_code == 201
    body = first.json()
    assert body["observation_published"] is True
    assert body["receipt_status"] == "accepted"
    assert body["observation_id"] is not None

    second = _tool_call(client, usage=_exact_usage())
    assert second.status_code == 200
    assert len(publisher.observations) == 1
    published = publisher.observations[0]
    assert published["principal_token"] == "ephemeral-principal-token"
    assert published["causation_id"] == UUID(start.json()["start_event_id"])
    assert published["usage"] == _exact_usage()


def test_estimates_require_bounded_evidence(
    lifecycle_client: tuple[TestClient, FakeStartPublisher, FakeToolPublisher],
) -> None:
    client, _, publisher = lifecycle_client
    assert _start(client).status_code == 201
    estimated = {
        "model": {
            "provider": "openai",
            "requested_model": "gpt-5.6-thinking",
            "resolved_model": "gpt-5.6-thinking",
        },
        "tokens": {"input_tokens": 90},
        "measurement_kind": "tokenizer_estimate",
        "covered_categories": ["input"],
    }
    assert _tool_call(client, usage=estimated).status_code == 422
    estimated["estimation"] = {
        "estimator_profile_id": "gateway-visible-input-v1",
        "estimator_version": "1.0.0",
        "confidence": 0.75,
        "lower_bound_tokens": 80,
        "upper_bound_tokens": 110,
        "covered_inputs": ["user_text", "visible_tool_arguments"],
        "excluded_inputs": ["system_context", "hidden_reasoning"],
        "evidence_ref": "gateway://estimation/msg-001/callback-001",
    }
    response = _tool_call(client, usage=estimated)
    assert response.status_code == 201
    assert len(publisher.observations) == 1


def test_callback_binding_and_session_fail_closed(
    lifecycle_client: tuple[TestClient, FakeStartPublisher, FakeToolPublisher],
) -> None:
    client, _, publisher = lifecycle_client
    assert _start(client).status_code == 201
    assert _tool_call(client).status_code == 201
    conflict = _tool_call(client, tool_call_id="different-tool-call")
    assert conflict.status_code == 409
    mismatch = _tool_call(
        client,
        callback_id="callback-002",
        session_id="different-session",
    )
    assert mismatch.status_code == 409
    missing = _tool_call(
        client,
        source_message_id="missing-message",
        callback_id="callback-003",
    )
    assert missing.status_code == 404
    assert publisher.observations == []


@pytest.mark.parametrize(
    "extra",
    [
        {"prompt": "forbidden"},
        {"response": "forbidden"},
        {"tool_arguments": {"secret": "forbidden"}},
        {"tool_result": "forbidden"},
        {"hidden_reasoning": "forbidden"},
        {"credentials": "forbidden"},
        {"tenant_id": "caller-controlled"},
        {"application_id": "caller-controlled"},
    ],
)
def test_tool_callback_forbids_content_and_identity(
    lifecycle_client: tuple[TestClient, FakeStartPublisher, FakeToolPublisher],
    extra: dict[str, object],
) -> None:
    client, _, publisher = lifecycle_client
    assert _start(client).status_code == 201
    response = _tool_call(client, extra=extra)
    assert response.status_code == 422
    assert publisher.observations == []


def test_seal_is_idempotent_and_rejects_new_callbacks(
    lifecycle_client: tuple[TestClient, FakeStartPublisher, FakeToolPublisher],
) -> None:
    client, _, publisher = lifecycle_client
    assert _start(client).status_code == 201
    observation = _tool_call(client, usage=_exact_usage())
    assert observation.status_code == 201

    first = _seal(client)
    assert first.status_code == 201
    first_body = first.json()
    assert first_body["created"] is True
    assert first_body["receipt_status"] == "accepted"
    assert first_body["last_observation_id"] == observation.json()["observation_id"]

    second = _seal(client)
    assert second.status_code == 200
    assert second.json()["created"] is False
    assert second.json()["seal_event_id"] == first_body["seal_event_id"]
    assert len(publisher.seals) == 1

    new_callback = _tool_call(
        client,
        callback_id="callback-after-seal",
        tool_call_id="tool-after-seal",
    )
    assert new_callback.status_code == 409
    retry_existing = _tool_call(client, usage=_exact_usage())
    assert retry_existing.status_code == 200


def test_seal_rejects_different_timestamp_retry(
    lifecycle_client: tuple[TestClient, FakeStartPublisher, FakeToolPublisher],
) -> None:
    client, _, _ = lifecycle_client
    assert _start(client).status_code == 201
    assert _seal(client).status_code == 201
    different = _seal(client, sealed_at="2026-07-23T16:06:00Z")
    assert different.status_code == 409


def test_persistence_schema_is_bounded_and_content_free(
    lifecycle_client: tuple[TestClient, FakeStartPublisher, FakeToolPublisher],
) -> None:
    client, _, _ = lifecycle_client
    assert _start(client).status_code == 201
    assert _tool_call(client, usage=_exact_usage()).status_code == 201
    assert _seal(client).status_code == 201

    from gateway_api import database

    inspector = inspect(database.engine)
    call_columns = {
        column["name"] for column in inspector.get_columns("lup_tool_calls")
    }
    seal_columns = {
        column["name"] for column in inspector.get_columns("lup_tool_phase_seals")
    }
    forbidden = {
        "prompt",
        "response",
        "reasoning_text",
        "credential",
        "secret",
        "tool_arguments",
        "tool_result",
        "tenant",
        "application_token",
    }
    for columns in (call_columns, seal_columns):
        assert not any(term in column for term in forbidden for column in columns)
    assert "usage_measurement" in call_columns
    assert "sealed_at" in seal_columns


def test_identifiers_are_principal_scoped_and_deterministic() -> None:
    from gateway_api.usage_tool_lifecycle import LupToolLifecycleService

    first = LupToolLifecycleService.callback_identifiers("user-a", "msg", "callback")
    repeated = LupToolLifecycleService.callback_identifiers("user-a", "msg", "callback")
    other = LupToolLifecycleService.callback_identifiers("user-b", "msg", "callback")
    assert first == repeated
    assert first != other
    assert LupToolLifecycleService.seal_identifier(
        "user-a", "msg"
    ) != LupToolLifecycleService.seal_identifier("user-b", "msg")


def test_sdk_seal_uses_deterministic_event_and_payload() -> None:
    publisher = object.__new__(SdkToolLifecyclePublisher)
    event_id = UUID("e125318a-ac7d-59ac-9ed1-e3c21542f901")
    causation_id = UUID("99fa8e3a-a764-51b1-ad3c-4d93a9a03658")
    observation_id = UUID("59a29833-25b8-5478-956a-546ab5e1ef3f")
    sealed_at = datetime(2026, 7, 23, 16, 5, tzinfo=UTC)

    class FakeClient:
        def close(self) -> None:
            return None

    class FakeContext:
        def seal_tool_phase(self):
            assert self._seal_event_id == event_id
            assert self._last_event_id == causation_id
            assert self._last_observation_id == observation_id
            assert self._seal_payload == {
                "event_id": str(event_id),
                "correlation_id": "cc85214f-b5b0-5c2a-8751-60238615a49e",
                "causation_id": str(causation_id),
                "tool_phase_sealed_at": "2026-07-23T16:05:00Z",
                "last_observation_id": str(observation_id),
            }
            return SimpleNamespace(
                status="accepted",
                receipt_id=UUID("30f7c20c-1690-57af-9855-fcc842427831"),
                accepted_at=sealed_at,
                broker_provider="test-broker",
                stream_sequence=29,
                correlation_id=UUID("cc85214f-b5b0-5c2a-8751-60238615a49e"),
            )

    context = FakeContext()
    publisher._open_context = lambda **_: (FakeClient(), context)
    task = SimpleNamespace(correlation_id="cc85214f-b5b0-5c2a-8751-60238615a49e")
    result = publisher.publish_seal(
        principal_token="ephemeral-token",
        task=task,
        event_id=event_id,
        causation_id=causation_id,
        last_observation_id=observation_id,
        sealed_at=sealed_at,
    )
    assert result.receipt_status == "accepted"


def test_sdk_observation_uses_pinned_measurement_contract() -> None:
    import pytest

    pytest.importorskip("klab_llm_usage", reason="Private LUP SDK not distributed with community source")
    publisher = object.__new__(SdkToolLifecyclePublisher)
    event_id = UUID("e125318a-ac7d-59ac-9ed1-e3c21542f902")
    observation_id = UUID("59a29833-25b8-5478-956a-546ab5e1ef40")
    causation_id = UUID("99fa8e3a-a764-51b1-ad3c-4d93a9a03658")
    occurred_at = datetime(2026, 7, 23, 16, 4, tzinfo=UTC)

    class FakeClient:
        def close(self) -> None:
            return None

    class FakeContext:
        def record_usage(self, measurement):
            assert str(measurement.measurement_kind) == "tokenizer_estimate"
            assert str(measurement.model.provider) == "openai"
            assert measurement.model.requested_model == "gpt-5.6-thinking"
            assert measurement.model.resolved_model == "gpt-5.6-thinking"
            assert measurement.tokens.input_tokens == 90
            assert measurement.tokens.output_tokens is None
            assert tuple(str(value) for value in measurement.covered_categories) == (
                "input",
            )
            assert (
                measurement.estimation.estimator_profile_id
                == "gateway-visible-input-v1"
            )
            assert measurement.estimation.lower_bound_tokens == 80
            assert measurement.estimation.upper_bound_tokens == 110
            assert tuple(
                str(value) for value in measurement.estimation.covered_inputs
            ) == ("user_text",)
            assert tuple(
                str(value) for value in measurement.estimation.excluded_inputs
            ) == ("hidden_reasoning",)
            assert measurement.event_id == event_id
            assert measurement.observation_id == observation_id
            assert measurement.causation_id == causation_id
            assert measurement.request_id == "request-001"
            assert measurement.occurred_at == occurred_at
            return SimpleNamespace(
                status="accepted",
                receipt_id=UUID("30f7c20c-1690-57af-9855-fcc842427832"),
                accepted_at=occurred_at,
                broker_provider="test-broker",
                stream_sequence=30,
                correlation_id=UUID("cc85214f-b5b0-5c2a-8751-60238615a49e"),
            )

    publisher._open_context = lambda **_: (FakeClient(), FakeContext())
    result = publisher.publish_observation(
        principal_token="ephemeral-token",
        task=SimpleNamespace(),
        event_id=event_id,
        observation_id=observation_id,
        causation_id=causation_id,
        request_id="request-001",
        occurred_at=occurred_at,
        usage={
            "model": {
                "provider": "openai",
                "requested_model": "gpt-5.6-thinking",
                "resolved_model": "gpt-5.6-thinking",
            },
            "tokens": {"input_tokens": 90},
            "measurement_kind": "tokenizer_estimate",
            "covered_categories": ["input"],
            "estimation": {
                "estimator_profile_id": "gateway-visible-input-v1",
                "estimator_version": "1.0.0",
                "confidence": 0.75,
                "lower_bound_tokens": 80,
                "upper_bound_tokens": 110,
                "covered_inputs": ["user_text"],
                "excluded_inputs": ["hidden_reasoning"],
                "evidence_ref": "gateway://estimation/msg-001/callback-001",
            },
        },
    )
    assert result.receipt_status == "accepted"


def test_tool_observation_joins_sdk_ledger_monitoring_and_langfuse_projection(
    lifecycle_client: tuple[TestClient, FakeStartPublisher, FakeToolPublisher],
) -> None:
    client, _, publisher = lifecycle_client
    start = _start(client)
    assert start.status_code == 201

    response = _tool_call(client, usage=_exact_usage())

    assert response.status_code == 201
    body = response.json()
    projection = body["correlation"]
    assert body["trace_id"] == start.json()["trace_id"]
    assert projection["trace_id"] == start.json()["trace_id"]
    assert projection["metadata"]["gatewaytaskusageid"] == body["task_usage_id"]
    assert projection["metadata"]["gatewaycorrelationid"] == body["correlation_id"]
    assert projection["metadata"]["gatewayrequestref"] == projection["request_ref"]
    assert projection["metadata"]["gatewaytoolcallref"] == projection["tool_call_ref"]
    assert (
        projection["metadata"]["gatewaycommandsessionref"]
        == projection["command_session_ref"]
    )
    serialized = repr(projection)
    assert "request-001" not in serialized
    assert "tool-call-001" not in serialized
    assert "command-session-001" not in serialized

    assert len(publisher.observations) == 1
    ledger_event = publisher.observations[0]
    task = ledger_event["task"]
    assert task.task_usage_id == body["task_usage_id"]
    assert task.correlation_id == body["correlation_id"]
    assert task.trace_id == projection["trace_id"]
    assert str(ledger_event["event_id"]) == body["observation_event_id"]
    assert str(ledger_event["observation_id"]) == body["observation_id"]


def test_tool_correlation_adds_owner_scoped_chat_context_only(
    lifecycle_client: tuple[TestClient, FakeStartPublisher, FakeToolPublisher],
) -> None:
    client, _, _ = lifecycle_client
    assert _start(client).status_code == 201

    from gateway_api import database
    from gateway_api.models import AgentToolCall, ChatContext, LupTaskStart

    owned_context_id = "c3cb4c91-7f2e-4f41-9f65-8f1281c55f76"
    owned_tool_call_id = "bf2e6246-a55c-47cf-af41-f77801e76c35"
    foreign_context_id = "02a7dc26-9e3e-424a-a969-c9ed60db9d2c"
    foreign_tool_call_id = "07004fc9-e4ee-4e42-840a-b9fb7902187b"

    with database.SessionLocal() as db:
        task = db.query(LupTaskStart).filter_by(source_message_id="msg-001").one()
        db.add(ChatContext(id=owned_context_id, owner_subject=task.owner_subject))
        db.add(
            AgentToolCall(
                id=owned_tool_call_id,
                owner_subject=task.owner_subject,
                chat_context_id=owned_context_id,
                tool_name="thin_client_read_file",
                arguments={},
            )
        )
        db.add(ChatContext(id=foreign_context_id, owner_subject="other-owner"))
        db.add(
            AgentToolCall(
                id=foreign_tool_call_id,
                owner_subject="other-owner",
                chat_context_id=foreign_context_id,
                tool_name="thin_client_read_file",
                arguments={},
            )
        )
        db.commit()

    owned = _tool_call(client, tool_call_id=owned_tool_call_id)
    assert owned.status_code == 201
    assert owned.json()["correlation"]["metadata"]["gatewaychatcontextid"] == owned_context_id

    foreign = _tool_call(
        client,
        callback_id="callback-foreign",
        tool_call_id=foreign_tool_call_id,
    )
    assert foreign.status_code == 201
    assert foreign.json()["correlation"]["metadata"]["gatewaychatcontextid"] is None
