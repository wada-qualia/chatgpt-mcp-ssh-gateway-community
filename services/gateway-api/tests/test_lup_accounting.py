from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid5

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect

from gateway_api.usage_accounting import PublishedTaskStart


class FakePublisher:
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
            stream_sequence=17,
            receipt_correlation_id=str(correlation_id),
            project_attribution_status="attributed",
            project_attribution_source="explicit",
            project_atlas_project_key="urn:atlas:catalog:entity:products/chatgpt-mcp-ssh-gateway",
            project_atlas_entity_id="atlas:test:gateway",
            project_git_commit="839d6757ea024a37bb193c13cb3e72f921472726",
            project_git_branch="prod",
        )


@pytest.fixture()
def lup_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TestClient, FakePublisher]:
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'gateway.db'}")
    monkeypatch.setenv("GATEWAY_SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("GATEWAY_JWT_SECRET", "test-jwt-secret")
    monkeypatch.setenv("GATEWAY_DEV_AUTH", "true")
    monkeypatch.setenv("GATEWAY_DOCKER_ENABLED", "false")
    monkeypatch.setenv("GATEWAY_LUP_ENABLED", "true")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://testserver")
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path / "workspace"))

    import gateway_api.config as config
    import gateway_api.database as database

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
    publisher = FakePublisher()
    app.state.gateway_runtime.usage_accounting.publisher = publisher
    with TestClient(app) as client:
        yield client, publisher


def _start(
    client: TestClient,
    *,
    source_message_id: str = "msg-001",
    session_id: str = "session-001",
    trace_id: str | None = "0123456789abcdef0123456789abcdef",
):
    body: dict[str, object] = {
        "source_message_id": source_message_id,
        "session_id": session_id,
    }
    if trace_id is not None:
        body["trace_id"] = trace_id
    return client.post(
        "/api/host/usage/tasks/start",
        headers={"Authorization": "Bearer ephemeral-principal-token"},
        json=body,
    )


def test_start_is_durable_and_idempotent(
    lup_client: tuple[TestClient, FakePublisher],
) -> None:
    client, publisher = lup_client
    first = _start(client)
    assert first.status_code == 201
    first_body = first.json()
    assert first_body["created"] is True
    assert first_body["receipt_status"] == "accepted"
    assert first_body["sdk_version"] == "0.1.0b2"
    assert (
        first_body["project_atlas_project_key"]
        == "urn:atlas:catalog:entity:products/chatgpt-mcp-ssh-gateway"
    )

    second = _start(client)
    assert second.status_code == 200
    second_body = second.json()
    assert second_body["created"] is False
    for name in ("task_usage_id", "correlation_id", "start_event_id", "receipt_id"):
        assert second_body[name] == first_body[name]
    assert len(publisher.calls) == 1
    call = publisher.calls[0]
    assert call["principal_token"] == "ephemeral-principal-token"
    assert call["source_message_id"] == "msg-001"
    assert call["session_id"] == "session-001"
    assert set(call) == {
        "principal_token",
        "task_usage_id",
        "correlation_id",
        "event_id",
        "source_message_id",
        "session_id",
        "trace_id",
    }


def test_message_binding_rejects_session_or_trace_mismatch(
    lup_client: tuple[TestClient, FakePublisher],
) -> None:
    client, publisher = lup_client
    assert _start(client).status_code == 201
    different_session = _start(client, session_id="session-002")
    assert different_session.status_code == 409
    different_trace = _start(client, trace_id="abcdef0123456789abcdef0123456789")
    assert different_trace.status_code == 409
    assert len(publisher.calls) == 1


@pytest.mark.parametrize(
    "extra",
    [
        {"prompt": "must never be accepted"},
        {"response": "must never be accepted"},
        {"hidden_reasoning": "must never be accepted"},
        {"tenant_id": "caller-controlled"},
        {"principal": "caller-controlled"},
        {"application_id": "caller-controlled"},
        {"credentials": "caller-controlled"},
    ],
)
def test_payload_forbids_content_identity_and_credentials(
    lup_client: tuple[TestClient, FakePublisher],
    extra: dict[str, str],
) -> None:
    client, publisher = lup_client
    response = client.post(
        "/api/host/usage/tasks/start",
        headers={"Authorization": "Bearer ephemeral-principal-token"},
        json={"source_message_id": "msg-forbidden", "session_id": "session-1", **extra},
    )
    assert response.status_code == 422
    assert publisher.calls == []


def test_bearer_and_w3c_trace_are_required_and_validated(
    lup_client: tuple[TestClient, FakePublisher],
) -> None:
    client, publisher = lup_client
    missing_bearer = client.post(
        "/api/host/usage/tasks/start",
        json={"source_message_id": "msg-1", "session_id": "session-1"},
    )
    assert missing_bearer.status_code == 401
    assert (
        _start(client, source_message_id="msg-zero", trace_id="0" * 32).status_code
        == 422
    )
    assert (
        _start(client, source_message_id="msg-short", trace_id="abc").status_code == 422
    )
    assert (
        _start(client, source_message_id="msg-invalid", trace_id="g" * 32).status_code
        == 422
    )
    assert publisher.calls == []


def test_persistence_schema_is_bounded_and_content_free(
    lup_client: tuple[TestClient, FakePublisher],
) -> None:
    client, _ = lup_client
    assert _start(client).status_code == 201

    import gateway_api.database as database

    columns = {
        column["name"]
        for column in inspect(database.engine).get_columns("lup_task_starts")
    }
    assert columns == {
        "task_usage_id",
        "owner_subject",
        "source_message_id",
        "session_id",
        "trace_id",
        "correlation_id",
        "start_event_id",
        "receipt_status",
        "receipt_id",
        "accepted_at",
        "broker_provider",
        "stream_sequence",
        "receipt_correlation_id",
        "project_attribution_status",
        "project_attribution_source",
        "project_atlas_project_key",
        "project_atlas_entity_id",
        "project_git_commit",
        "project_git_branch",
        "created_at",
        "updated_at",
    }
    forbidden = {
        "prompt",
        "response",
        "reasoning",
        "credential",
        "token",
        "tenant",
        "payload",
        "body",
    }
    assert not any(term in column for term in forbidden for column in columns)


def test_invalid_sdk_endpoint_fails_closed() -> None:
    from importlib.util import find_spec
    from fastapi import HTTPException

    from gateway_api.config import Settings
    from gateway_api.usage_accounting import SdkTaskStartPublisher

    publisher = SdkTaskStartPublisher(
        Settings(
            gateway_lup_enabled=True,
            gateway_lup_endpoint="not-an-endpoint-alias",
        )
    )
    with pytest.raises(HTTPException) as raised:
        publisher.publish_start(
            principal_token="ephemeral-principal-token",
            task_usage_id=UUID("d2760c41-3155-55e1-8e84-c21316947d37"),
            correlation_id=UUID("cc85214f-b5b0-5c2a-8751-60238615a49e"),
            event_id=UUID("1f235843-b847-54cf-b00d-f35edc83e25c"),
            source_message_id="msg-invalid-endpoint",
            session_id="session-1",
            trace_id=None,
        )
    assert raised.value.status_code == 503
    expected_detail = (
        "LUP SDK is not installed"
        if find_spec("klab_llm_usage") is None
        else "LUP client configuration is invalid"
    )
    assert raised.value.detail == expected_detail


def test_lup_application_secret_is_redacted() -> None:
    from gateway_api.config import Settings

    settings = Settings(gateway_lup_application_client_secret="super-secret-value")
    assert settings.gateway_lup_application_client_secret.get_secret_value() == (
        "super-secret-value"
    )
    assert "super-secret-value" not in repr(settings)


def test_identifiers_are_stable_and_principal_scoped() -> None:
    from gateway_api.usage_accounting import LupUsageAccountingService

    first = LupUsageAccountingService.identifiers("user-a", "message-1")
    repeated = LupUsageAccountingService.identifiers("user-a", "message-1")
    other_user = LupUsageAccountingService.identifiers("user-b", "message-1")
    other_message = LupUsageAccountingService.identifiers("user-a", "message-2")

    assert first == repeated
    assert len(set(first)) == 3
    assert first != other_user
    assert first != other_message


def test_disabled_accounting_fails_before_publish(
    lup_client: tuple[TestClient, FakePublisher],
) -> None:
    client, publisher = lup_client
    runtime = client.app.state.gateway_runtime
    runtime.usage_accounting.settings.gateway_lup_enabled = False

    response = _start(client, source_message_id="msg-disabled")

    assert response.status_code == 503
    assert response.json()["detail"] == "LUP accounting is disabled"
    assert publisher.calls == []


def test_start_correlation_joins_gateway_sdk_and_langfuse_projection(
    lup_client: tuple[TestClient, FakePublisher],
) -> None:
    client, publisher = lup_client
    trace_id = "0123456789abcdef0123456789abcdef"
    traceparent = f"00-{trace_id}-0123456789abcdef-01"

    response = client.post(
        "/api/host/usage/tasks/start",
        headers={
            "Authorization": "Bearer ephemeral-principal-token",
            "traceparent": traceparent,
        },
        json={
            "source_message_id": "msg-correlation",
            "session_id": "session-correlation-user-controlled",
            "trace_id": trace_id,
        },
    )

    assert response.status_code == 201
    body = response.json()
    projection = body["correlation"]
    assert projection["trace_id"] == trace_id
    assert projection["session_id"].startswith("gateway-")
    assert projection["metadata"]["gatewaytaskusageid"] == body["task_usage_id"]
    assert projection["metadata"]["gatewaycorrelationid"] == body["correlation_id"]
    assert projection["metadata"]["gatewayrequestref"] == projection["request_ref"]
    assert "session-correlation-user-controlled" not in repr(projection)

    assert len(publisher.calls) == 1
    sdk_event = publisher.calls[0]
    assert str(sdk_event["task_usage_id"]) == body["task_usage_id"]
    assert str(sdk_event["correlation_id"]) == body["correlation_id"]
    assert sdk_event["trace_id"] == projection["trace_id"]
    assert sdk_event["session_id"] == body["session_id"]


def test_start_rejects_conflicting_body_and_inbound_trace_before_publish(
    lup_client: tuple[TestClient, FakePublisher],
) -> None:
    client, publisher = lup_client
    response = client.post(
        "/api/host/usage/tasks/start",
        headers={
            "Authorization": "Bearer ephemeral-principal-token",
            "traceparent": ("00-abcdef0123456789abcdef0123456789-0123456789abcdef-01"),
        },
        json={
            "source_message_id": "msg-conflicting-trace",
            "session_id": "session-conflicting-trace",
            "trace_id": "0123456789abcdef0123456789abcdef",
        },
    )

    assert response.status_code == 409
    assert "conflict" in response.json()["detail"].lower()
    assert publisher.calls == []


def test_correlation_openapi_is_strict_and_allowlisted(
    lup_client: tuple[TestClient, FakePublisher],
) -> None:
    client, _ = lup_client
    spec = client.get("/openapi.json").json()
    schemas = spec["components"]["schemas"]

    correlation = schemas["LupCorrelationOut"]
    metadata = schemas["LupCorrelationMetadataOut"]
    assert correlation["additionalProperties"] is False
    assert metadata["additionalProperties"] is False
    assert set(metadata["properties"]) == {
        "gatewaytaskusageid",
        "gatewaycorrelationid",
        "gatewaysessionref",
        "gatewayrequestref",
        "gatewaytoolcallref",
        "gatewaycommandsessionref",
        "gatewaychatcontextid",
    }
    assert set(metadata["required"]) == {
        "gatewaytaskusageid",
        "gatewaycorrelationid",
        "gatewaysessionref",
        "gatewayrequestref",
    }
    assert correlation["properties"]["metadata"]["$ref"].endswith(
        "/LupCorrelationMetadataOut"
    )

    for response_schema in (
        "LupTaskStartOut",
        "LupToolCallOut",
        "LupToolPhaseSealOut",
        "LupTaskTerminalOut",
    ):
        assert schemas[response_schema]["properties"]["correlation"]["$ref"].endswith(
            "/LupCorrelationOut"
        )
