from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp import types

from gateway_api import mcp_upstream_invocation as invocation_module
from gateway_api.mcp_upstream import (
    UpstreamCallResult,
    UpstreamMcpError,
    UpstreamMcpManager,
)


def manager() -> UpstreamMcpManager:
    return UpstreamMcpManager(public_base_url="https://gateway.example.test")


def recorded_invocation(**overrides: Any) -> SimpleNamespace:
    values = {
        "id": "invocation-1",
        "actor_subject": "actor-a",
        "revision_id": "revision-1",
        "arguments_sha256": "digest-1",
        "preparation_id": None,
        "approval_request_id": None,
        "execution_permit_id": None,
        "completed_at": object(),
        "outcome": "succeeded",
        "normalized_error_code": None,
        "normalized_error_detail": None,
        "unknown_outcome": False,
        "response_metadata": {"serialized_bytes": 24, "truncated": False},
        "response_sha256": "sha-original",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def replay(
    service: UpstreamMcpManager, existing: SimpleNamespace
) -> UpstreamCallResult:
    return service._replay_existing_invocation(
        existing,
        actor_subject="actor-a",
        revision_id="revision-1",
        arguments_sha256="digest-1",
        preparation_id=None,
        approval_request_id=None,
        execution_permit_id=None,
    )


def test_reexported_result_identity_and_original_manager_signature() -> None:
    assert UpstreamCallResult is invocation_module.UpstreamCallResult
    assert (
        inspect.signature(UpstreamMcpManager.call_exact_revision)
        .parameters["revision_id"]
        .kind
        == inspect.Parameter.KEYWORD_ONLY
    )


def test_existing_success_replay_returns_only_evidence() -> None:
    result = replay(manager(), recorded_invocation())
    assert result.invocation_id == "invocation-1"
    assert result.replayed is True
    assert result.is_error is False
    assert result.payload["structuredContent"]["gatewayReplay"] == {
        "invocationId": "invocation-1",
        "outcome": "succeeded",
        "responseSha256": "sha-original",
        "originalSerializedBytes": 24,
        "originalTruncated": False,
    }
    assert (
        "original upstream response body is not retained"
        in result.payload["content"][0]["text"]
    )


@pytest.mark.parametrize(
    ("override", "expected_code"),
    [
        ({"actor_subject": "different"}, "MCP_IDEMPOTENCY_CONFLICT"),
        ({"revision_id": "different"}, "MCP_IDEMPOTENCY_CONFLICT"),
        ({"arguments_sha256": "different"}, "MCP_IDEMPOTENCY_CONFLICT"),
        ({"approval_request_id": "different"}, "MCP_IDEMPOTENCY_CONFLICT"),
        ({"execution_permit_id": "different"}, "MCP_IDEMPOTENCY_CONFLICT"),
        ({"preparation_id": "different"}, "MCP_IDEMPOTENCY_CONFLICT"),
        ({"completed_at": None}, "MCP_INVOCATION_IN_PROGRESS"),
        ({"outcome": "running"}, "MCP_INVOCATION_IN_PROGRESS"),
    ],
)
def test_replay_enforces_exact_authorization_context(
    override: dict[str, Any], expected_code: str
) -> None:
    with pytest.raises(UpstreamMcpError) as raised:
        replay(manager(), recorded_invocation(**override))
    assert raised.value.code == expected_code
    assert raised.value.http_status == 409


def test_unknown_outcome_fails_closed_without_reexecution() -> None:
    with pytest.raises(UpstreamMcpError) as raised:
        replay(
            manager(),
            recorded_invocation(
                outcome="unknown",
                unknown_outcome=True,
                normalized_error_code="MCP_CALL_TIMEOUT",
            ),
        )
    assert raised.value.code == "MCP_CALL_TIMEOUT"
    assert raised.value.unknown_outcome is True
    assert raised.value.metadata["replayed"] is True


def test_previous_failed_invocation_preserves_recorded_error() -> None:
    with pytest.raises(UpstreamMcpError) as raised:
        replay(
            manager(),
            recorded_invocation(
                outcome="failed",
                normalized_error_code="MCP_TOOL_SCHEMA_CHANGED",
                normalized_error_detail="previously failed",
            ),
        )
    assert raised.value.code == "MCP_TOOL_SCHEMA_CHANGED"
    assert raised.value.message == "previously failed"


def test_redaction_does_not_expose_credentials_or_excessive_strings() -> None:
    payload = {
        "access_token": "secret",
        "nested": [{"password": "hidden", "value": "x" * 700}],
        "safe": "visible",
    }
    redacted = invocation_module._redact_structure(payload)
    assert redacted["access_token"] == "[REDACTED]"
    assert redacted["nested"][0]["password"] == "[REDACTED]"
    assert redacted["nested"][0]["value"].endswith("…")
    assert redacted["safe"] == "visible"
    assert len(redacted["nested"][0]["value"]) == 513


def test_result_projection_preserves_mcp_text_and_error_flag() -> None:
    service = manager()
    raw = types.CallToolResult(
        content=[types.TextContent(type="text", text="sample response")],
        isError=True,
    )
    result = service._limit_result(raw)
    assert isinstance(result, UpstreamCallResult)
    assert result.payload["content"][0]["text"] == "sample response"
    assert result.payload["isError"] is True
    assert result.serialized_bytes > 0


def test_manager_delegates_exact_revision_with_all_security_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = manager()
    db = MagicMock()
    expected = UpstreamCallResult(
        payload={"content": []}, truncated=False, serialized_bytes=2
    )
    delegate = AsyncMock(return_value=expected)
    monkeypatch.setattr(invocation_module, "invoke_exact_revision", delegate)

    async def scenario() -> None:
        result = await service.call_exact_revision(
            db,
            owner_subject="tenant-a",
            actor_subject="actor-a",
            revision_id="revision-1",
            arguments={"q": 1},
            timeout_seconds=4,
            idempotency_key="key-1",
            gateway_tool_call_id="call-1",
            correlation_id="correlation-1",
            preparation_id="preparation-1",
            approval_request_id="approval-1",
            execution_permit_id="permit-1",
        )
        assert result is expected

    asyncio.run(scenario())
    delegate.assert_awaited_once_with(
        service,
        db,
        owner_subject="tenant-a",
        actor_subject="actor-a",
        revision_id="revision-1",
        arguments={"q": 1},
        timeout_seconds=4,
        idempotency_key="key-1",
        gateway_tool_call_id="call-1",
        correlation_id="correlation-1",
        preparation_id="preparation-1",
        approval_request_id="approval-1",
        execution_permit_id="permit-1",
    )


def test_manager_delegates_thin_client_invocation_exactly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = manager()
    db = MagicMock()
    server = SimpleNamespace(id="server-1")
    evidence = SimpleNamespace(id="invocation-1")
    expected = types.CallToolResult(content=[types.TextContent(type="text", text="ok")])
    delegate = AsyncMock(return_value=expected)
    monkeypatch.setattr(invocation_module, "call_thin_client", delegate)

    async def scenario() -> None:
        result = await service._call_thin_client(
            db,
            server=server,
            tool_name="hello",
            revision_id="revision-1",
            schema_hash="digest",
            catalog_generation=5,
            arguments={"q": 1},
            action_class="write",
            timeout_seconds=2,
            idempotency_key="key-1",
            invocation=evidence,
        )
        assert result is expected

    asyncio.run(scenario())
    delegate.assert_awaited_once_with(
        service,
        db,
        server=server,
        tool_name="hello",
        revision_id="revision-1",
        schema_hash="digest",
        catalog_generation=5,
        arguments={"q": 1},
        action_class="write",
        timeout_seconds=2,
        idempotency_key="key-1",
        invocation=evidence,
    )
