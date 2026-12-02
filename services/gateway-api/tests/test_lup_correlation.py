from __future__ import annotations

import pytest
from fastapi import HTTPException
from gateway_api.usage_correlation import LangfuseCorrelationAdapter

TRACE_A = "0123456789abcdef0123456789abcdef"
TRACE_B = "abcdef0123456789abcdef0123456789"
TRACEPARENT_A = f"00-{TRACE_A}-0123456789abcdef-01"
TRACEPARENT_B = f"00-{TRACE_B}-fedcba9876543210-01"
TASK_ID = "8f3e22d0-e0d8-5cb4-96aa-45274715d805"
CORRELATION_ID = "cc85214f-b5b0-5c2a-8751-60238615a49e"


def test_resolves_explicit_inbound_and_generated_trace_context() -> None:
    adapter = LangfuseCorrelationAdapter()

    assert (
        adapter.resolve_trace_id(
            explicit_trace_id=TRACE_A,
            inbound_traceparent=TRACEPARENT_A,
            active_traceparent=TRACEPARENT_B,
        )
        == TRACE_A
    )
    assert (
        adapter.resolve_trace_id(
            explicit_trace_id=None,
            inbound_traceparent=TRACEPARENT_A,
            active_traceparent=TRACEPARENT_B,
        )
        == TRACE_A
    )
    assert (
        adapter.resolve_trace_id(
            explicit_trace_id=None,
            inbound_traceparent=None,
            active_traceparent=TRACEPARENT_B,
        )
        == TRACE_B
    )


def test_rejects_conflicting_explicit_and_inbound_trace_identifiers() -> None:
    adapter = LangfuseCorrelationAdapter()

    with pytest.raises(HTTPException) as raised:
        adapter.resolve_trace_id(
            explicit_trace_id=TRACE_A,
            inbound_traceparent=TRACEPARENT_B,
            active_traceparent=TRACEPARENT_B,
        )

    assert raised.value.status_code == 409
    assert "conflict" in raised.value.detail.lower()


@pytest.mark.parametrize(
    "traceparent",
    [
        None,
        "",
        f"ff-{TRACE_A}-0123456789abcdef-01",
        f"00-{'0' * 32}-0123456789abcdef-01",
        f"00-{TRACE_A}-{'0' * 16}-01",
        "not-a-traceparent",
    ],
)
def test_rejects_invalid_traceparents(traceparent: str | None) -> None:
    assert LangfuseCorrelationAdapter.parse_traceparent(traceparent) is None


def test_builds_content_free_bounded_join_projection() -> None:
    adapter = LangfuseCorrelationAdapter()
    binding = adapter.bind(
        trace_id=TRACE_A,
        task_usage_id=TASK_ID,
        correlation_id=CORRELATION_ID,
        session_id="chat-session-user-controlled",
        request_id="gateway-request-user-controlled",
        tool_call_id="tool-call-user-controlled",
        command_session_id="command-session-user-controlled",
    )

    assert binding.trace_id == TRACE_A
    assert binding.session_id.startswith("gateway-")
    assert len(binding.session_id) == 72
    assert set(binding.metadata) == {
        "gatewaytaskusageid",
        "gatewaycorrelationid",
        "gatewaysessionref",
        "gatewayrequestref",
        "gatewaytoolcallref",
        "gatewaycommandsessionref",
    }
    assert binding.metadata["gatewaytaskusageid"] == TASK_ID
    assert binding.metadata["gatewaycorrelationid"] == CORRELATION_ID
    assert binding.request_ref == binding.metadata["gatewayrequestref"]
    assert binding.tool_call_ref == binding.metadata["gatewaytoolcallref"]
    assert binding.command_session_ref == binding.metadata["gatewaycommandsessionref"]
    assert all(key.isalnum() for key in binding.metadata)
    assert all(
        isinstance(value, str) and len(value) <= 200
        for value in binding.metadata.values()
    )

    serialized = repr(binding.as_dict()).lower()
    for forbidden in (
        "prompt",
        "response",
        "tool payload",
        "authorization",
        "bearer",
        "password",
        "secret",
    ):
        assert forbidden not in serialized
    for raw_identifier in (
        "chat-session-user-controlled",
        "gateway-request-user-controlled",
        "tool-call-user-controlled",
        "command-session-user-controlled",
    ):
        assert raw_identifier not in serialized


def test_references_are_deterministic_and_domain_separated() -> None:
    adapter = LangfuseCorrelationAdapter()
    first = adapter.bind(
        trace_id=TRACE_A,
        task_usage_id=TASK_ID,
        correlation_id=CORRELATION_ID,
        session_id="same",
        request_id="same",
        tool_call_id="same",
        command_session_id="same",
    )
    second = adapter.bind(
        trace_id=TRACE_A,
        task_usage_id=TASK_ID,
        correlation_id=CORRELATION_ID,
        session_id="same",
        request_id="same",
        tool_call_id="same",
        command_session_id="same",
    )

    assert first == second
    refs = {
        first.metadata["gatewaysessionref"],
        first.metadata["gatewayrequestref"],
        first.metadata["gatewaytoolcallref"],
        first.metadata["gatewaycommandsessionref"],
    }
    assert len(refs) == 4


def test_rejects_control_characters_and_oversized_identifiers() -> None:
    adapter = LangfuseCorrelationAdapter()
    common = {
        "trace_id": TRACE_A,
        "task_usage_id": TASK_ID,
        "correlation_id": CORRELATION_ID,
        "session_id": "session",
        "request_id": "request",
    }

    with pytest.raises(ValueError, match="control"):
        adapter.bind(**common, tool_call_id="tool\ncall")
    with pytest.raises(ValueError, match="limit"):
        adapter.bind(**(common | {"session_id": "s" * 4097}))


def test_request_span_is_used_only_for_the_same_trace() -> None:
    assert (
        LangfuseCorrelationAdapter.request_id_from_traceparent(
            TRACEPARENT_A, expected_trace_id=TRACE_A
        )
        == "0123456789abcdef"
    )
    assert (
        LangfuseCorrelationAdapter.request_id_from_traceparent(
            TRACEPARENT_A, expected_trace_id=TRACE_B
        )
        is None
    )


def test_chat_context_uuid_is_allowlisted_without_changing_existing_identifiers() -> None:
    adapter = LangfuseCorrelationAdapter()
    chat_context_id = "c3cb4c91-7f2e-4f41-9f65-8f1281c55f76"

    binding = adapter.bind(
        trace_id=TRACE_A,
        task_usage_id=TASK_ID,
        correlation_id=CORRELATION_ID,
        session_id="session",
        request_id="request",
        tool_call_id="tool-call",
        chat_context_id=chat_context_id,
    )

    assert binding.trace_id == TRACE_A
    assert binding.metadata["gatewaytaskusageid"] == TASK_ID
    assert binding.metadata["gatewaycorrelationid"] == CORRELATION_ID
    assert binding.metadata["gatewaychatcontextid"] == chat_context_id
    assert "gatewaychatcontextid" in adapter.metadata_keys

    with pytest.raises(ValueError, match="chat_context_id must be a UUID"):
        adapter.bind(
            trace_id=TRACE_A,
            task_usage_id=TASK_ID,
            correlation_id=CORRELATION_ID,
            session_id="session",
            request_id="request",
            chat_context_id="not-a-uuid",
        )
