from __future__ import annotations

import json
import re
import time
import uuid
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any, Protocol

from jsonschema import Draft202012Validator, ValidationError
from mcp import ClientSession, types
from sqlalchemy.orm import Session

from .mcp_invocation_persistence import (
    existing_invocation,
    persist_invocation_started,
    persist_invocation_terminal,
)
from .mcp_federation import get_revision, get_server, get_tool
from .mcp_federation_policy import sha256_json
from .mcp_federation_runtime import (
    FederationTelemetry,
    new_traceparent,
    sanitize_untrusted,
)
from .mcp_rich_fidelity import (
    RichFidelityError,
    project_call_result,
    sdk_tool_descriptor,
    tool_descriptor_hash,
)
from .mcp_upstream_errors import UpstreamMcpError
from .models import McpInvocation, McpRuntimeConnection, McpServer, utcnow
from .thin_client_control import ThinClientConnectionManager, ThinClientMcpError


_SECRET_KEY_PATTERN = re.compile(
    r"(?:token|secret|password|credential|authorization|cookie|private[_-]?key)",
    re.IGNORECASE,
)


@dataclass(slots=True)
class UpstreamCallResult:
    payload: dict[str, Any]
    truncated: bool
    serialized_bytes: int
    invocation_id: str | None = None
    is_error: bool = False
    client_meta: dict[str, Any] = field(default_factory=dict)
    media_bytes: int = 0
    replayed: bool = False


class InvocationHost(Protocol):
    federation_writes_paused: bool
    call_timeout_seconds: float
    max_text_bytes: int
    max_result_bytes: int
    max_content_items: int
    telemetry: FederationTelemetry
    thin_client_transport: ThinClientConnectionManager

    def _bounded(self, server: McpServer) -> AbstractAsyncContextManager[None]: ...

    def _session(
        self, db: Session, server: McpServer
    ) -> AbstractAsyncContextManager[tuple[ClientSession, Any, str | None]]: ...

    def _replay_existing_invocation(
        self,
        existing: McpInvocation,
        *,
        actor_subject: str,
        revision_id: str,
        arguments_sha256: str,
        preparation_id: str | None,
        approval_request_id: str | None,
        execution_permit_id: str | None,
    ) -> UpstreamCallResult: ...

    async def _call_thin_client(
        self,
        db: Session,
        *,
        server: McpServer,
        tool_name: str,
        revision_id: str,
        schema_hash: str,
        catalog_generation: int,
        arguments: dict[str, Any],
        action_class: str,
        timeout_seconds: float,
        idempotency_key: str | None,
        invocation: McpInvocation,
    ) -> types.CallToolResult: ...

    async def _find_upstream_tool(self, session: ClientSession, name: str) -> Any: ...

    async def _call_with_protocol_timeout(
        self,
        session: ClientSession,
        name: str,
        arguments: dict[str, Any],
        timeout_seconds: float,
        *,
        meta: dict[str, Any] | None = None,
    ) -> types.CallToolResult: ...

    def _limit_result(self, result: types.CallToolResult) -> UpstreamCallResult: ...

    def _record_success(self, server_id: str) -> None: ...

    def _record_failure(self, server_id: str, error: UpstreamMcpError) -> None: ...

    def _mark_failure(
        self, db: Session, server: McpServer, error: UpstreamMcpError
    ) -> None: ...


def replay_existing_invocation(
    control: InvocationHost,
    existing: McpInvocation,
    *,
    actor_subject: str,
    revision_id: str,
    arguments_sha256: str,
    preparation_id: str | None,
    approval_request_id: str | None,
    execution_permit_id: str | None,
) -> UpstreamCallResult:
    expected_context = {
        "actor_subject": actor_subject,
        "revision_id": revision_id,
        "arguments_sha256": arguments_sha256,
        "preparation_id": preparation_id,
        "approval_request_id": approval_request_id,
        "execution_permit_id": execution_permit_id,
    }
    if any(
        getattr(existing, field) != expected
        for field, expected in expected_context.items()
    ):
        raise UpstreamMcpError(
            "MCP_IDEMPOTENCY_CONFLICT",
            "MCP invocation idempotency key was reused with a different request",
            http_status=409,
            metadata={
                "invocation_id": existing.id,
                "outcome": existing.outcome,
            },
        )

    replay_metadata = {
        "invocation_id": existing.id,
        "outcome": existing.outcome,
    }
    if existing.completed_at is None or existing.outcome == "running":
        raise UpstreamMcpError(
            "MCP_INVOCATION_IN_PROGRESS",
            "An invocation with this idempotency key is still in progress",
            retryable=True,
            http_status=409,
            metadata=replay_metadata,
        )
    if existing.normalized_error_code or existing.unknown_outcome:
        replay_metadata["replayed"] = True
        if existing.normalized_error_code:
            replay_metadata["normalized_error_code"] = existing.normalized_error_code
        control.telemetry.increment(
            "invocation_replayed", outcome=existing.outcome or "unknown"
        )
        raise UpstreamMcpError(
            existing.normalized_error_code or "MCP_INVOCATION_RECORDED_FAILURE",
            existing.normalized_error_detail
            or "A previous invocation with this idempotency key requires reconciliation",
            http_status=409,
            unknown_outcome=existing.unknown_outcome,
            metadata=replay_metadata,
        )

    original_metadata = dict(existing.response_metadata or {})
    replay_evidence = {
        "invocationId": existing.id,
        "outcome": existing.outcome,
        "responseSha256": existing.response_sha256,
        "originalSerializedBytes": original_metadata.get("serialized_bytes"),
        "originalTruncated": bool(original_metadata.get("truncated")),
    }
    payload = {
        "content": [
            {
                "type": "text",
                "text": (
                    "Gateway replayed prior invocation evidence; "
                    "the original upstream response body is not retained."
                ),
            }
        ],
        "structuredContent": {"gatewayReplay": replay_evidence},
        "isError": existing.outcome != "succeeded",
    }
    serialized_bytes = len(
        json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
    )
    control.telemetry.increment(
        "invocation_replayed", outcome=existing.outcome or "unknown"
    )
    return UpstreamCallResult(
        payload=payload,
        truncated=False,
        serialized_bytes=serialized_bytes,
        invocation_id=existing.id,
        is_error=existing.outcome != "succeeded",
        replayed=True,
    )


async def invoke_exact_revision(
    control: InvocationHost,
    db: Session,
    *,
    owner_subject: str,
    actor_subject: str,
    revision_id: str,
    arguments: dict[str, Any],
    timeout_seconds: float | None = None,
    idempotency_key: str | None = None,
    gateway_tool_call_id: str | None = None,
    correlation_id: str | None = None,
    preparation_id: str | None = None,
    approval_request_id: str | None = None,
    execution_permit_id: str | None = None,
) -> UpstreamCallResult:
    revision = get_revision(db, owner_subject=owner_subject, revision_id=revision_id)
    tool = get_tool(db, owner_subject=owner_subject, tool_id=revision.tool_id)
    server = get_server(db, owner_subject=owner_subject, server_id=revision.server_id)
    arguments_sha256 = sha256_json(arguments)
    if idempotency_key:
        existing = existing_invocation(
            db,
            owner_subject=owner_subject,
            idempotency_key=idempotency_key,
        )
        if existing is not None:
            return control._replay_existing_invocation(
                existing,
                actor_subject=actor_subject,
                revision_id=revision.id,
                arguments_sha256=arguments_sha256,
                preparation_id=preparation_id,
                approval_request_id=approval_request_id,
                execution_permit_id=execution_permit_id,
            )
    if control.federation_writes_paused and revision.action_class in {
        "write",
        "destructive",
        "production",
    }:
        control.telemetry.increment(
            "writes_paused_rejected", outcome=revision.action_class
        )
        raise UpstreamMcpError(
            "MCP_FEDERATION_WRITES_PAUSED",
            "MCP federation write actions are paused by the emergency control",
            http_status=503,
        )
    traceparent = new_traceparent()
    operation_started = time.monotonic()
    try:
        Draft202012Validator.check_schema(revision.input_schema)
        Draft202012Validator(revision.input_schema).validate(arguments)
    except ValidationError as exc:
        raise UpstreamMcpError(
            "MCP_ARGUMENT_VALIDATION_FAILED",
            f"Arguments do not match the recorded schema at {list(exc.path)}",
            http_status=422,
        ) from exc
    except Exception as exc:
        raise UpstreamMcpError(
            "MCP_PROTOCOL_MISMATCH",
            "Recorded upstream tool schema is invalid",
            http_status=409,
        ) from exc
    invocation = McpInvocation(
        id=str(uuid.uuid4()),
        owner_subject=owner_subject,
        actor_subject=actor_subject,
        gateway_tool_call_id=gateway_tool_call_id,
        correlation_id=correlation_id,
        server_id=server.id,
        tool_id=tool.id,
        revision_id=revision.id,
        schema_hash=revision.schema_hash,
        action_class=revision.action_class,
        arguments_redacted=_redact_structure(arguments),
        arguments_sha256=arguments_sha256,
        preparation_id=preparation_id,
        approval_request_id=approval_request_id,
        execution_permit_id=execution_permit_id,
        idempotency_key=idempotency_key,
        started_at=utcnow(),
        created_at=utcnow(),
    )
    existing = persist_invocation_started(
        db,
        invocation,
        actor_subject=actor_subject,
        owner_subject=owner_subject,
        idempotency_key=idempotency_key,
        payload={
            "invocation_id": invocation.id,
            "server_id": server.id,
            "tool_id": tool.id,
            "revision_id": revision.id,
            "schema_hash": revision.schema_hash,
            "action_class": revision.action_class,
            "traceparent": traceparent,
            "correlation_id": correlation_id,
        },
    )
    if existing is not None:
        return control._replay_existing_invocation(
            existing,
            actor_subject=actor_subject,
            revision_id=revision.id,
            arguments_sha256=arguments_sha256,
            preparation_id=preparation_id,
            approval_request_id=approval_request_id,
            execution_permit_id=execution_permit_id,
        )
    control.telemetry.increment(
        "invocation_started", action_class=revision.action_class
    )
    try:
        async with control._bounded(server):
            if server.origin == "thin_client":
                raw = await control._call_thin_client(
                    db,
                    server=server,
                    tool_name=tool.upstream_name,
                    revision_id=revision.id,
                    schema_hash=revision.schema_hash,
                    catalog_generation=revision.catalog_generation,
                    arguments=arguments,
                    action_class=revision.action_class,
                    timeout_seconds=timeout_seconds or control.call_timeout_seconds,
                    idempotency_key=idempotency_key,
                    invocation=invocation,
                )
            else:
                async with control._session(db, server) as (session, _, _):
                    current = await control._find_upstream_tool(
                        session, tool.upstream_name
                    )
                    current_hash = tool_descriptor_hash(sdk_tool_descriptor(current))
                    if current_hash != revision.schema_hash:
                        raise UpstreamMcpError(
                            "MCP_TOOL_SCHEMA_CHANGED",
                            "The upstream tool schema changed after selection",
                            http_status=409,
                        )
                    raw = await control._call_with_protocol_timeout(
                        session,
                        tool.upstream_name,
                        arguments,
                        timeout_seconds or control.call_timeout_seconds,
                        meta={
                            "gateway": {
                                "idempotency_key": idempotency_key,
                                "correlation_id": correlation_id,
                                "preparation_id": preparation_id,
                                "approval_request_id": approval_request_id,
                                "execution_permit_id": execution_permit_id,
                            }
                        },
                    )
        limited = control._limit_result(raw)
        if revision.output_schema and raw.structured_content is not None:
            try:
                Draft202012Validator(revision.output_schema).validate(
                    raw.structured_content
                )
            except ValidationError as exc:
                raise UpstreamMcpError(
                    "MCP_PROTOCOL_MISMATCH",
                    "Upstream structured output does not match its recorded schema",
                ) from exc
        invocation.outcome = "failed" if raw.is_error else "succeeded"
        invocation.response_metadata = {
            "truncated": limited.truncated,
            "serialized_bytes": limited.serialized_bytes,
            "upstream_is_error": bool(raw.is_error),
            "media_bytes": limited.media_bytes,
            "client_meta_present": bool(limited.client_meta),
            "client_meta_sha256": sha256_json(limited.client_meta)
            if limited.client_meta
            else None,
            "client_only_meta": limited.client_meta,
        }
        invocation.response_sha256 = sha256_json(limited.payload)
        invocation.completed_at = utcnow()
        duration_seconds = max(0.0, time.monotonic() - operation_started)
        event_type = (
            "gateway.mcp.invocation.failed.v1"
            if raw.is_error
            else "gateway.mcp.invocation.completed.v1"
        )
        persist_invocation_terminal(
            db,
            invocation,
            event_type=event_type,
            actor_subject=actor_subject,
            owner_subject=owner_subject,
            action="mcp.invocation.completed",
            payload={
                "invocation_id": invocation.id,
                "server_id": server.id,
                "tool_id": tool.id,
                "revision_id": revision.id,
                "schema_hash": revision.schema_hash,
                "action_class": revision.action_class,
                "outcome": invocation.outcome,
                "duration_seconds": duration_seconds,
                "serialized_bytes": limited.serialized_bytes,
                "truncated": limited.truncated,
                "traceparent": traceparent,
                "correlation_id": correlation_id,
            },
            status="error" if raw.is_error else "success",
        )
        control.telemetry.increment(
            "invocation_completed", outcome=invocation.outcome or "unknown"
        )
        control.telemetry.observe_latency(
            "tool_call", invocation.outcome or "unknown", duration_seconds
        )
        control._record_success(server.id)
        limited.invocation_id = invocation.id
        limited.is_error = bool(raw.is_error)
        return limited
    except UpstreamMcpError as exc:
        invocation.outcome = "unknown" if exc.unknown_outcome else "failed"
        invocation.unknown_outcome = exc.unknown_outcome
        invocation.normalized_error_code = exc.code
        invocation.normalized_error_detail = exc.message[:1000]
        invocation.completed_at = utcnow()
        duration_seconds = max(0.0, time.monotonic() - operation_started)
        persist_invocation_terminal(
            db,
            invocation,
            event_type="gateway.mcp.invocation.failed.v1",
            actor_subject=actor_subject,
            owner_subject=owner_subject,
            action="mcp.invocation.failed",
            payload={
                "invocation_id": invocation.id,
                "server_id": server.id,
                "tool_id": tool.id,
                "revision_id": revision.id,
                "schema_hash": revision.schema_hash,
                "action_class": revision.action_class,
                "outcome": invocation.outcome,
                "error_code": exc.code,
                "retryable": exc.retryable,
                "unknown_outcome": exc.unknown_outcome,
                "duration_seconds": duration_seconds,
                "traceparent": traceparent,
                "correlation_id": correlation_id,
            },
            status="error",
        )
        control.telemetry.increment("invocation_failed", outcome=exc.code)
        control.telemetry.observe_latency("tool_call", exc.code, duration_seconds)
        control._record_failure(server.id, exc)
        control._mark_failure(db, server, exc)
        raise


async def call_thin_client(
    control: InvocationHost,
    db: Session,
    *,
    server: McpServer,
    tool_name: str,
    revision_id: str,
    schema_hash: str,
    catalog_generation: int,
    arguments: dict[str, Any],
    action_class: str,
    timeout_seconds: float,
    idempotency_key: str | None,
    invocation: McpInvocation,
) -> types.CallToolResult:
    if not server.thin_client_id or not server.runtime_id or not server.local_server_id:
        raise UpstreamMcpError(
            "MCP_PROTOCOL_MISMATCH",
            "Thin-client MCP server identity is incomplete",
            http_status=409,
        )
    try:
        connection = control.thin_client_transport.active_mcp_connection(
            server.thin_client_id,
            runtime_id=server.runtime_id,
            local_server_id=server.local_server_id,
        )
    except ThinClientMcpError as exc:
        raise UpstreamMcpError(
            exc.code,
            exc.message,
            retryable=exc.retryable,
            http_status=exc.http_status,
            unknown_outcome=exc.unknown_outcome,
        ) from exc
    runtime = (
        db.query(McpRuntimeConnection)
        .filter(
            McpRuntimeConnection.owner_subject == server.owner_subject,
            McpRuntimeConnection.server_id == server.id,
            McpRuntimeConnection.thin_client_id == server.thin_client_id,
            McpRuntimeConnection.runtime_id == server.runtime_id,
            McpRuntimeConnection.connection_instance_id
            == connection.connection_instance_id,
            McpRuntimeConnection.state == "online",
        )
        .one_or_none()
    )
    if runtime is None:
        raise UpstreamMcpError(
            "MCP_STALE_CONNECTION",
            "Thin-client MCP runtime evidence is stale",
            retryable=True,
            http_status=409,
        )
    request_id = str(uuid.uuid4())
    invocation.runtime_connection_id = runtime.id
    invocation.connection_instance_id = connection.connection_instance_id
    invocation.thin_client_request_id = request_id
    db.commit()
    try:
        response = await control.thin_client_transport.request_mcp(
            server.thin_client_id,
            runtime_id=server.runtime_id,
            local_server_id=server.local_server_id,
            connection_instance_id=connection.connection_instance_id,
            request_id=request_id,
            server_id=server.id,
            revision_id=revision_id,
            tool_name=tool_name,
            schema_hash=schema_hash,
            catalog_generation=catalog_generation,
            arguments=arguments,
            action_class=action_class,
            timeout_seconds=timeout_seconds,
            idempotency_key=idempotency_key,
        )
    except ThinClientMcpError as exc:
        raise UpstreamMcpError(
            exc.code,
            exc.message,
            retryable=exc.retryable,
            http_status=exc.http_status,
            unknown_outcome=exc.unknown_outcome,
        ) from exc
    if (
        str(response.get("schema_hash", "")) != schema_hash
        or int(response.get("catalog_generation", -1)) != catalog_generation
    ):
        raise UpstreamMcpError(
            "MCP_TOOL_SCHEMA_CHANGED",
            "Local MCP result does not match the selected catalog revision",
            http_status=409,
            unknown_outcome=action_class in {"write", "destructive", "production"},
        )
    if response.get("type") == "mcp_call_failed":
        raise UpstreamMcpError(
            str(response.get("code") or "MCP_PROTOCOL_MISMATCH")[:120],
            str(response.get("message") or "Local MCP call failed")[:500],
            retryable=bool(response.get("retryable", False)),
            unknown_outcome=bool(response.get("unknown_outcome", False)),
            http_status=int(response.get("http_status", 502)),
        )
    result = response.get("result")
    if response.get("type") != "mcp_call_result" or not isinstance(result, dict):
        raise UpstreamMcpError(
            "MCP_PROTOCOL_MISMATCH",
            "Local MCP runtime returned an invalid call result",
        )
    try:
        return types.CallToolResult.model_validate(result)
    except Exception as exc:
        raise UpstreamMcpError(
            "MCP_PROTOCOL_MISMATCH",
            "Local MCP result does not match the MCP CallToolResult contract",
        ) from exc


def limit_invocation_result(
    control: InvocationHost, result: types.CallToolResult
) -> UpstreamCallResult:
    raw_payload = result.model_dump(mode="json", by_alias=True, exclude_none=True)
    structured_content = raw_payload.pop("structuredContent", None)
    payload = sanitize_untrusted(
        raw_payload,
        max_string=max(control.max_text_bytes, control.max_result_bytes),
    )
    if structured_content is not None:
        payload["structuredContent"] = structured_content
    try:
        projection = project_call_result(
            payload,
            max_text_bytes=control.max_text_bytes,
            max_result_bytes=control.max_result_bytes,
            max_content_items=control.max_content_items,
        )
    except RichFidelityError as exc:
        if exc.code in {"MCP_RESULT_TOO_LARGE", "MCP_MEDIA_TOO_LARGE"}:
            control.telemetry.increment("result_rejected", outcome="too_large")
        raise UpstreamMcpError(
            exc.code,
            exc.message,
            http_status=exc.http_status,
        ) from exc
    if projection.truncated:
        control.telemetry.increment("result_truncated", outcome="bounded")
    return UpstreamCallResult(
        payload=projection.model_payload,
        truncated=projection.truncated,
        serialized_bytes=projection.serialized_bytes,
        client_meta=projection.client_meta,
        media_bytes=projection.media_bytes,
    )


def _redact_structure(value: Any) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            redacted[key] = (
                "[REDACTED]"
                if _SECRET_KEY_PATTERN.search(key)
                else _redact_structure(item)
            )
        return redacted
    if isinstance(value, list):
        return [_redact_structure(item) for item in value[:100]]
    if isinstance(value, str) and len(value) > 512:
        return value[:512] + "…"
    return value
