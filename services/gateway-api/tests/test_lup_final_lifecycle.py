from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid5

import pytest
from fastapi.testclient import TestClient
from gateway_api.usage_accounting import PublishedTaskStart
from gateway_api.usage_final_lifecycle import (
    PublishedTaskTerminal,
    SdkFinalLifecyclePublisher,
)
from gateway_api.usage_tool_lifecycle import PublishedLifecycleEvent
from sqlalchemy import inspect


class FakeStartPublisher:
    def publish_start(self, **kwargs: object) -> PublishedTaskStart:
        event_id = kwargs["event_id"]
        correlation_id = kwargs["correlation_id"]
        assert isinstance(event_id, UUID)
        assert isinstance(correlation_id, UUID)
        return PublishedTaskStart(
            receipt_status="accepted",
            receipt_id=str(uuid5(event_id, "receipt")),
            accepted_at=datetime.now(UTC),
            broker_provider="test-broker",
            stream_sequence=1,
            receipt_correlation_id=str(correlation_id),
            project_attribution_status="attributed",
            project_attribution_source="explicit",
            project_atlas_project_key="urn:atlas:catalog:entity:products/chatgpt-mcp-ssh-gateway",
            project_atlas_entity_id="atlas:test:gateway",
            project_git_commit="9f35750e9aebcb7db283df596885f03f8525bebc",
            project_git_branch="prod",
        )


class FakeToolPublisher:
    def publish_observation(self, **kwargs: object) -> PublishedLifecycleEvent:
        return _receipt(kwargs["event_id"], kwargs["task"].correlation_id, 2)

    def publish_seal(self, **kwargs: object) -> PublishedLifecycleEvent:
        return _receipt(kwargs["event_id"], kwargs["task"].correlation_id, 3)


class FakeFinalPublisher:
    def __init__(self) -> None:
        self.completions: list[dict[str, object]] = []
        self.abandonments: list[dict[str, object]] = []

    def publish_completion(self, **kwargs: object) -> PublishedTaskTerminal:
        values = dict(kwargs)
        self.completions.append(values)
        task = values["task"]
        observation_event_id = values["final_observation_event_id"]
        observation = (
            _receipt(observation_event_id, task.correlation_id, 4)
            if observation_event_id is not None
            else None
        )
        return PublishedTaskTerminal(
            observation=observation,
            terminal=_receipt(values["terminal_event_id"], task.correlation_id, 5),
        )

    def publish_abandonment(self, **kwargs: object) -> PublishedTaskTerminal:
        values = dict(kwargs)
        self.abandonments.append(values)
        task = values["task"]
        return PublishedTaskTerminal(
            observation=None,
            terminal=_receipt(values["terminal_event_id"], task.correlation_id, 6),
        )


def _receipt(
    event_id: object, correlation_id: str, sequence: int
) -> PublishedLifecycleEvent:
    assert isinstance(event_id, UUID)
    return PublishedLifecycleEvent(
        receipt_status="accepted",
        receipt_id=str(uuid5(event_id, "receipt")),
        accepted_at=datetime.now(UTC),
        broker_provider="test-broker",
        stream_sequence=sequence,
        receipt_correlation_id=correlation_id,
    )


@pytest.fixture()
def final_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TestClient, FakeFinalPublisher]:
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
    final_publisher = FakeFinalPublisher()
    app.state.gateway_runtime.usage_accounting.publisher = FakeStartPublisher()
    app.state.gateway_runtime.usage_tool_lifecycle.publisher = FakeToolPublisher()
    app.state.gateway_runtime.usage_final_lifecycle.publisher = final_publisher
    with TestClient(app) as client:
        yield client, final_publisher


_HEADERS = {"Authorization": "Bearer ephemeral-principal-token"}


def _start(client: TestClient, message: str = "msg-final"):
    return client.post(
        "/api/host/usage/tasks/start",
        headers=_HEADERS,
        json={
            "source_message_id": message,
            "session_id": "session-final",
            "trace_id": "0123456789abcdef0123456789abcdef",
        },
    )


def _complete(
    client: TestClient,
    *,
    message: str = "msg-final",
    mode: str = "host_observed",
    callback_id: str = "final-callback-1",
    extra: dict[str, object] | None = None,
):
    body: dict[str, object] = {
        "source_message_id": message,
        "session_id": "session-final",
        "callback_id": callback_id,
        "delivery_state": "delivered",
        "completion_mode": mode,
        "completed_at": "2026-07-24T11:00:00Z",
    }
    if extra:
        body.update(extra)
    return client.post(
        "/api/host/usage/tasks/final-response/complete",
        headers=_HEADERS,
        json=body,
    )


def _abandon(
    client: TestClient,
    *,
    message: str = "msg-final",
    reason: str = "timeout",
    callback_id: str = "abandon-callback-1",
    extra: dict[str, object] | None = None,
):
    body: dict[str, object] = {
        "source_message_id": message,
        "session_id": "session-final",
        "callback_id": callback_id,
        "reason_code": reason,
        "abandoned_at": "2026-07-24T11:00:00Z",
    }
    if extra:
        body.update(extra)
    return client.post(
        "/api/host/usage/tasks/final-response/abandon",
        headers=_HEADERS,
        json=body,
    )


def _provider_usage() -> dict[str, object]:
    return {
        "model": {
            "provider": "openai",
            "requested_model": "gpt-5.6-thinking",
            "resolved_model": "gpt-5.6-thinking-2026-07-01",
        },
        "tokens": {
            "input_tokens": 300,
            "output_tokens": 45,
            "provider_total_tokens": 345,
        },
        "measurement_kind": "provider_exact",
        "covered_categories": ["input", "output", "provider_total"],
    }


def _final_response_estimate() -> dict[str, object]:
    return {
        "model": {
            "provider": "openai",
            "requested_model": "gpt-5.6-thinking",
            "resolved_model": "gpt-5.6-thinking-2026-07-01",
        },
        "visible_character_count": 420,
        "visible_utf8_byte_count": 420,
        "visible_word_count": 78,
    }


def _tool_call(client: TestClient, message: str = "msg-final"):
    return client.post(
        "/api/host/usage/tasks/tool-calls",
        headers=_HEADERS,
        json={
            "source_message_id": message,
            "session_id": "session-final",
            "callback_id": "tool-callback-1",
            "tool_call_id": "tool-call-1",
            "occurred_at": "2026-07-24T10:58:00Z",
            "usage": _provider_usage(),
        },
    )


def _seal(client: TestClient, message: str = "msg-final"):
    return client.post(
        "/api/host/usage/tasks/tool-phase/seal",
        headers=_HEADERS,
        json={
            "source_message_id": message,
            "session_id": "session-final",
            "sealed_at": "2026-07-24T10:59:00Z",
        },
    )


def test_host_observed_completion_is_durable_idempotent_and_content_free(
    final_client: tuple[TestClient, FakeFinalPublisher],
) -> None:
    client, publisher = final_client
    assert _start(client).status_code == 201

    first = _complete(client)
    assert first.status_code == 201
    body = first.json()
    assert body["created"] is True
    assert body["terminal_kind"] == "completed"
    assert body["completion_mode"] == "host_observed"
    assert body["delivery_state"] == "delivered"
    assert body["final_observation_id"] is None
    assert body["terminal_receipt_status"] == "accepted"

    repeated = _complete(client)
    assert repeated.status_code == 200
    assert repeated.json()["terminal_event_id"] == body["terminal_event_id"]
    assert len(publisher.completions) == 1
    assert publisher.completions[0]["usage"] is None
    assert publisher.completions[0]["principal_token"] == ("ephemeral-principal-token")


def test_provider_exact_publishes_numeric_observation_before_completion(
    final_client: tuple[TestClient, FakeFinalPublisher],
) -> None:
    client, publisher = final_client
    start = _start(client)
    assert start.status_code == 201

    response = _complete(
        client,
        mode="provider_exact",
        extra={"request_id": "provider-request-1", "usage": _provider_usage()},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["final_observation_event_id"] is not None
    assert body["final_observation_id"] is not None
    assert body["observation_receipt_status"] == "accepted"
    call = publisher.completions[0]
    assert call["causation_id"] == UUID(start.json()["start_event_id"])
    assert call["request_id"] == "provider-request-1"
    assert call["usage"] == _provider_usage()


def test_completion_modes_are_strict_and_estimation_is_gateway_generated(
    final_client: tuple[TestClient, FakeFinalPublisher],
) -> None:
    client, publisher = final_client
    assert _start(client).status_code == 201
    assert _complete(client, mode="provider_exact").status_code == 422
    assert (
        _complete(
            client,
            mode="host_observed",
            extra={"usage": _provider_usage()},
        ).status_code
        == 422
    )
    assert _complete(client, mode="recovered").status_code == 422
    recovered = _complete(
        client,
        mode="recovered",
        extra={"recovery_id": "host-recovery-1"},
    )
    assert recovered.status_code == 201
    assert recovered.json()["recovery_id"] == "host-recovery-1"
    assert len(publisher.completions) == 1

    other_message = "msg-estimated"
    assert _start(client, other_message).status_code == 201
    assert (
        _complete(
            client,
            message=other_message,
            mode="estimated_final_response",
        ).status_code
        == 422
    )
    assert (
        _complete(
            client,
            message=other_message,
            mode="estimated_final_response",
            extra={
                "usage": _provider_usage(),
                "final_response_estimate": _final_response_estimate(),
            },
        ).status_code
        == 422
    )
    estimated = _complete(
        client,
        message=other_message,
        mode="estimated_final_response",
        extra={"final_response_estimate": _final_response_estimate()},
    )
    assert estimated.status_code == 201
    assert estimated.json()["completion_mode"] == "estimated_final_response"
    assert estimated.json()["final_observation_id"] is not None
    assert len(publisher.completions) == 2


def test_estimated_final_response_is_numeric_bounded_and_content_free(
    final_client: tuple[TestClient, FakeFinalPublisher],
) -> None:
    client, publisher = final_client
    message = "msg-estimated-evidence"
    assert _start(client, message).status_code == 201

    response = _complete(
        client,
        message=message,
        callback_id="estimate-callback-1",
        mode="estimated_final_response",
        extra={
            "request_id": "estimate-request-1",
            "final_response_estimate": _final_response_estimate(),
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["created"] is True
    assert body["completion_mode"] == "estimated_final_response"
    assert body["final_observation_event_id"] is not None
    assert body["final_observation_id"] is not None
    assert body["observation_receipt_status"] == "accepted"

    call = publisher.completions[0]
    assert call["completion_mode"] == "estimated_final_response"
    assert call["request_id"] == "estimate-request-1"
    usage = call["usage"]
    assert isinstance(usage, dict)
    assert usage["tokens"] == {"output_tokens": 105}
    assert usage["measurement_kind"] == "heuristic_estimate"
    assert usage["covered_categories"] == ["output"]
    evidence = usage["estimation"]
    assert evidence["estimator_profile_id"] == "gateway-visible-final-response-v1"
    assert evidence["estimator_version"] == "1.0.0"
    assert evidence["confidence"] == 0.72
    assert evidence["lower_bound_tokens"] <= 105 <= evidence["upper_bound_tokens"]
    assert evidence["covered_inputs"] == ["final_response"]
    assert evidence["excluded_inputs"] == [
        "system_context",
        "hidden_reasoning",
        "provider_transformations",
        "cached_context",
        "unknown_internal_calls",
    ]
    serialized = json.dumps(usage, sort_keys=True)
    assert "response_text" not in serialized
    assert "hidden_reasoning_text" not in serialized

    from gateway_api import database
    from gateway_api.models import LupTaskTerminal

    with database.SessionLocal() as db:
        terminal = db.query(LupTaskTerminal).filter_by(source_message_id=message).one()
        assert terminal.final_usage_measurement == usage
        persisted = json.dumps(terminal.final_usage_measurement, sort_keys=True)
        assert "response_text" not in persisted
        assert "hidden_reasoning_text" not in persisted

    repeated = _complete(
        client,
        message=message,
        callback_id="estimate-callback-1",
        mode="estimated_final_response",
        extra={
            "request_id": "estimate-request-1",
            "final_response_estimate": _final_response_estimate(),
        },
    )
    assert repeated.status_code == 200
    assert repeated.json()["terminal_event_id"] == body["terminal_event_id"]
    assert len(publisher.completions) == 1

    raw_message = "msg-estimated-raw"
    assert _start(client, raw_message).status_code == 201
    raw = _final_response_estimate()
    raw["text"] = "raw final response must never enter this API"
    assert (
        _complete(
            client,
            message=raw_message,
            mode="estimated_final_response",
            extra={"final_response_estimate": raw},
        ).status_code
        == 422
    )

    invalid_message = "msg-estimated-invalid-counts"
    assert _start(client, invalid_message).status_code == 201
    invalid = _final_response_estimate()
    invalid["visible_utf8_byte_count"] = 419
    assert (
        _complete(
            client,
            message=invalid_message,
            mode="estimated_final_response",
            extra={"final_response_estimate": invalid},
        ).status_code
        == 422
    )


@pytest.mark.parametrize(
    "reason",
    [
        "caller_cancelled",
        "host_disconnected",
        "timeout",
        "process_crash",
        "recovery_expired",
        "policy_rejected",
    ],
)
def test_abandonment_reason_mapping(
    final_client: tuple[TestClient, FakeFinalPublisher],
    reason: str,
) -> None:
    client, publisher = final_client
    message = f"msg-{reason}"
    assert _start(client, message).status_code == 201
    response = _abandon(client, message=message, reason=reason)
    assert response.status_code == 201
    assert response.json()["terminal_kind"] == "abandoned"
    assert response.json()["reason_code"] == reason
    assert publisher.abandonments[-1]["reason_code"] == reason


def test_terminal_outcome_is_immutable_and_principal_scoped(
    final_client: tuple[TestClient, FakeFinalPublisher],
) -> None:
    client, publisher = final_client
    assert _start(client).status_code == 201
    assert _complete(client).status_code == 201
    assert _abandon(client).status_code == 409
    assert _complete(client, callback_id="different-callback").status_code == 409
    assert len(publisher.completions) == 1
    assert publisher.abandonments == []

    missing = _complete(client, message="unknown-message")
    assert missing.status_code == 404
    wrong_session = client.post(
        "/api/host/usage/tasks/final-response/complete",
        headers=_HEADERS,
        json={
            "source_message_id": "msg-final",
            "session_id": "other-session",
            "callback_id": "other",
            "delivery_state": "delivered",
            "completion_mode": "host_observed",
        },
    )
    assert wrong_session.status_code == 409


def test_tool_phase_must_be_sealed_and_terminal_blocks_new_tool_events(
    final_client: tuple[TestClient, FakeFinalPublisher],
) -> None:
    client, _ = final_client
    assert _start(client).status_code == 201
    tool = _tool_call(client)
    assert tool.status_code == 201

    from gateway_api import database
    from gateway_api.models import LupTaskTerminal

    with database.SessionLocal() as db:
        assert db.query(LupTaskTerminal).count() == 0

    assert _complete(client).status_code == 409
    seal = _seal(client)
    assert seal.status_code == 201
    assert _complete(client).status_code == 201

    assert _tool_call(client).status_code == 200
    assert _seal(client).status_code == 200
    new_tool = client.post(
        "/api/host/usage/tasks/tool-calls",
        headers=_HEADERS,
        json={
            "source_message_id": "msg-final",
            "session_id": "session-final",
            "callback_id": "tool-after-terminal",
            "tool_call_id": "tool-after-terminal",
        },
    )
    assert new_tool.status_code == 409


def test_abandonment_does_not_require_tool_seal(
    final_client: tuple[TestClient, FakeFinalPublisher],
) -> None:
    client, publisher = final_client
    assert _start(client).status_code == 201
    tool = _tool_call(client)
    assert tool.status_code == 201
    response = _abandon(client, reason="host_disconnected")
    assert response.status_code == 201
    call = publisher.abandonments[0]
    assert call["causation_id"] == UUID(tool.json()["observation_event_id"])
    assert call["last_observation_id"] == UUID(tool.json()["observation_id"])


@pytest.mark.parametrize(
    "extra",
    [
        {"response": "forbidden"},
        {"final_response": "forbidden"},
        {"prompt": "forbidden"},
        {"hidden_reasoning": "forbidden"},
        {"credentials": "forbidden"},
        {"tenant_id": "caller-controlled"},
        {"principal": "caller-controlled"},
        {"application_id": "caller-controlled"},
    ],
)
def test_terminal_payload_forbids_content_credentials_and_identity(
    final_client: tuple[TestClient, FakeFinalPublisher],
    extra: dict[str, object],
) -> None:
    client, publisher = final_client
    assert _start(client).status_code == 201
    assert _complete(client, extra=extra).status_code == 422
    assert publisher.completions == []


def test_terminal_schema_is_bounded_and_content_free(
    final_client: tuple[TestClient, FakeFinalPublisher],
) -> None:
    client, _ = final_client
    assert _start(client).status_code == 201
    assert _complete(client).status_code == 201

    from gateway_api import database

    columns = {
        column["name"]
        for column in inspect(database.engine).get_columns("lup_task_terminals")
    }
    assert {
        "terminal_event_id",
        "task_usage_id",
        "callback_id",
        "terminal_kind",
        "completion_mode",
        "delivery_state",
        "reason_code",
        "final_usage_measurement",
        "terminal_at",
    }.issubset(columns)
    forbidden = {
        "response_text",
        "prompt",
        "reasoning_text",
        "credential",
        "secret",
        "application_token",
        "principal_token",
    }
    assert columns.isdisjoint(forbidden)


def test_static_and_dynamic_openapi_expose_explicit_terminal_callbacks(
    final_client: tuple[TestClient, FakeFinalPublisher],
) -> None:
    import yaml

    client, _ = final_client
    dynamic_spec = client.get("/openapi.json").json()
    dynamic_paths = dynamic_spec["paths"]
    root = Path(__file__).resolve().parents[3]
    static_spec = yaml.safe_load(
        (root / "openapi" / "gateway.openapi.yaml").read_text(encoding="utf-8")
    )
    static_paths = static_spec["paths"]
    expected = {
        "/api/host/usage/tasks/start",
        "/api/host/usage/tasks/tool-calls",
        "/api/host/usage/tasks/tool-phase/seal",
        "/api/host/usage/tasks/final-response/complete",
        "/api/host/usage/tasks/final-response/abandon",
    }
    assert expected.issubset(dynamic_paths)
    assert expected.issubset(static_paths)
    dynamic_complete = dynamic_spec["components"]["schemas"][
        "LupFinalResponseCompleteCreate"
    ]
    assert (
        "estimated_final_response"
        in dynamic_complete["properties"]["completion_mode"]["enum"]
    )
    assert "final_response_estimate" in dynamic_complete["properties"]
    static_complete = static_paths["/api/host/usage/tasks/final-response/complete"][
        "post"
    ]["requestBody"]["content"]["application/json"]["schema"]
    assert (
        "estimated_final_response"
        in static_complete["properties"]["completion_mode"]["enum"]
    )
    assert (
        static_complete["properties"]["final_response_estimate"]["additionalProperties"]
        is False
    )


def test_sdk_completion_uses_deterministic_payload() -> None:
    import pytest

    pytest.importorskip("klab_llm_usage", reason="Private LUP SDK not distributed with community source")
    publisher = object.__new__(SdkFinalLifecyclePublisher)
    task = SimpleNamespace(
        task_usage_id="d2760c41-3155-55e1-8e84-c21316947d37",
        correlation_id="cc85214f-b5b0-5c2a-8751-60238615a49e",
    )
    terminal_id = UUID("6f632fa1-a1aa-50c9-a7db-c0b8d17a086f")
    causation_id = UUID("99fa8e3a-a764-51b1-ad3c-4d93a9a03658")
    completed_at = datetime(2026, 7, 24, 11, tzinfo=UTC)

    class FakeClient:
        def close(self) -> None:
            return None

    class FakeContext:
        _last_event_id = None
        _last_observation_id = None
        _complete_event_id = None
        _complete_payload = None

        def complete(self, completion):
            assert self._complete_event_id == terminal_id
            assert self._complete_payload == {
                "event_id": str(terminal_id),
                "correlation_id": task.correlation_id,
                "causation_id": str(causation_id),
                "response_completed_at": "2026-07-24T11:00:00Z",
                "completion_mode": "host_observed",
                "final_observation_id": None,
            }
            assert str(completion.completion_mode) == "host_observed"
            return SimpleNamespace(
                status="accepted",
                receipt_id=UUID("c52045fc-1747-532a-bbb9-bec220649746"),
                accepted_at=completed_at,
                broker_provider="test-broker",
                stream_sequence=10,
                correlation_id=UUID(task.correlation_id),
            )

    publisher._open_context = lambda **_: (FakeClient(), FakeContext())
    result = publisher.publish_completion(
        principal_token="principal-token",
        task=task,
        terminal_event_id=terminal_id,
        causation_id=causation_id,
        completed_at=completed_at,
        completion_mode="host_observed",
        final_observation_event_id=None,
        final_observation_id=None,
        prior_observation_id=None,
        request_id="callback",
        usage=None,
    )
    assert result.observation is None
    assert result.terminal.receipt_status == "accepted"


def test_disabled_terminal_lifecycle_fails_before_publish(
    final_client: tuple[TestClient, FakeFinalPublisher],
) -> None:
    client, publisher = final_client
    assert _start(client).status_code == 201
    client.app.state.gateway_runtime.usage_final_lifecycle.settings.gateway_lup_enabled = False
    response = _complete(client)
    assert response.status_code == 503
    assert publisher.completions == []
