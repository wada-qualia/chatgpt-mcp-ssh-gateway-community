from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Protocol

from mcp import ClientSession, types
from mcp.shared.exceptions import MCPError
from mcp_types import REQUEST_TIMEOUT

from .mcp_federation_runtime import FederationTelemetry, SlidingWindowLimiter
from .mcp_upstream_errors import UpstreamMcpError
from .models import McpServer


@dataclass(slots=True)
class CircuitState:
    failures: int = 0
    open_until_monotonic: float = 0.0
    last_error_code: str | None = None
    open_count: int = 0
    half_open_probe_active: bool = False

    @property
    def state(self) -> str:
        now = time.monotonic()
        if self.open_until_monotonic > now:
            return "open"
        if self.failures:
            return "half_open"
        return "closed"


class CallLifecycleHost(Protocol):
    federation_enabled: bool
    federation_writes_paused: bool
    pilot_owner_subjects: set[str]
    max_concurrency_per_server: int
    max_concurrency_per_tenant: int
    calls_per_minute_per_server: int
    calls_per_minute_per_tenant: int
    circuit_failure_threshold: int
    circuit_open_seconds: float
    circuit_max_open_seconds: float
    telemetry: FederationTelemetry
    _circuits: dict[str, CircuitState]
    _semaphores: dict[str, asyncio.Semaphore]
    _tenant_semaphores: dict[str, asyncio.Semaphore]
    _server_rate: SlidingWindowLimiter
    _tenant_rate: SlidingWindowLimiter
    _active_calls: set[asyncio.Task[Any]]

    def federation_enabled_for(self, owner_subject: str) -> bool: ...


async def call_with_protocol_timeout(
    control: CallLifecycleHost,
    session: ClientSession,
    name: str,
    arguments: dict[str, Any],
    timeout_seconds: float,
    *,
    meta: dict[str, Any] | None = None,
) -> types.CallToolResult:
    task = asyncio.create_task(
        session.call_tool(
            name,
            arguments,
            read_timeout_seconds=timeout_seconds,
            meta=meta,
        )
    )
    control._active_calls.add(task)
    task.add_done_callback(control._active_calls.discard)
    try:
        result = await task
    except asyncio.CancelledError as exc:
        raise UpstreamMcpError(
            "MCP_CALL_CANCELLED",
            "Upstream call was cancelled",
            http_status=499,
        ) from exc
    except MCPError as exc:
        if exc.code == REQUEST_TIMEOUT:
            raise UpstreamMcpError(
                "MCP_CALL_TIMEOUT",
                "Upstream call exceeded the Gateway deadline; the SDK sent protocol cancellation",
                retryable=False,
                unknown_outcome=True,
                http_status=504,
            ) from exc
        message = str(exc.message)[:500]
        if "cancel" in message.lower():
            raise UpstreamMcpError(
                "MCP_CALL_CANCELLED",
                "Upstream call was cancelled",
                http_status=499,
            ) from exc
        raise UpstreamMcpError(
            "MCP_PROTOCOL_MISMATCH",
            "Upstream MCP call failed",
        ) from exc
    if not isinstance(result, types.CallToolResult):
        raise UpstreamMcpError(
            "MCP_PROTOCOL_MISMATCH",
            "Upstream MCP call returned a non-terminal tool result",
        )
    return result


@contextlib.asynccontextmanager
async def bounded_upstream_call(
    control: CallLifecycleHost, server: McpServer
) -> AsyncIterator[None]:
    if not control.federation_enabled_for(server.owner_subject):
        control.telemetry.increment("emergency_disabled", outcome="rejected")
        raise UpstreamMcpError(
            "MCP_FEDERATION_DISABLED",
            "MCP federation is disabled by the emergency control",
            http_status=503,
        )
    if server.status == "disabled":
        raise UpstreamMcpError(
            "MCP_SERVER_DISABLED",
            "Upstream MCP server is disabled",
            http_status=409,
        )
    if not control._server_rate.acquire(server.id, control.calls_per_minute_per_server):
        control.telemetry.increment("quota_rejected", scope="server")
        raise UpstreamMcpError(
            "MCP_QUOTA_EXCEEDED",
            "Upstream MCP server rate quota exceeded",
            retryable=True,
            http_status=429,
        )
    tenant_key = server.owner_subject
    if not control._tenant_rate.acquire(
        tenant_key, control.calls_per_minute_per_tenant
    ):
        control.telemetry.increment("quota_rejected", scope="tenant")
        raise UpstreamMcpError(
            "MCP_QUOTA_EXCEEDED",
            "Tenant MCP federation rate quota exceeded",
            retryable=True,
            http_status=429,
        )
    circuit = control._circuits.setdefault(server.id, CircuitState())
    now = time.monotonic()
    if circuit.open_until_monotonic > now:
        control.telemetry.increment("circuit_rejected", state="open")
        raise UpstreamMcpError(
            "MCP_SERVER_OFFLINE",
            "Upstream MCP circuit is open",
            retryable=True,
            http_status=503,
        )
    half_open = bool(circuit.failures)
    if half_open and circuit.half_open_probe_active:
        control.telemetry.increment("circuit_rejected", state="half_open")
        raise UpstreamMcpError(
            "MCP_SERVER_OFFLINE",
            "Upstream MCP circuit half-open probe is already running",
            retryable=True,
            http_status=503,
        )
    if half_open:
        circuit.half_open_probe_active = True
    server_semaphore = control._semaphores.setdefault(
        server.id, asyncio.Semaphore(control.max_concurrency_per_server)
    )
    tenant_semaphore = control._tenant_semaphores.setdefault(
        tenant_key, asyncio.Semaphore(control.max_concurrency_per_tenant)
    )
    try:
        async with tenant_semaphore, server_semaphore:
            control.telemetry.active_calls += 1
            try:
                yield
            finally:
                control.telemetry.active_calls = max(
                    0, control.telemetry.active_calls - 1
                )
    finally:
        if half_open:
            circuit.half_open_probe_active = False


def record_upstream_success(control: CallLifecycleHost, server_id: str) -> None:
    previous = control._circuits.get(server_id, CircuitState()).state
    control._circuits[server_id] = CircuitState()
    if previous != "closed":
        control.telemetry.increment(
            "circuit_transition", from_state=previous, to_state="closed"
        )


def record_upstream_failure(
    control: CallLifecycleHost, server_id: str, error: UpstreamMcpError
) -> None:
    circuit = control._circuits.setdefault(server_id, CircuitState())
    previous = circuit.state
    circuit.failures += 1
    circuit.last_error_code = error.code
    circuit.half_open_probe_active = False
    if circuit.failures >= control.circuit_failure_threshold:
        circuit.open_count += 1
        delay = min(
            control.circuit_max_open_seconds,
            control.circuit_open_seconds * (2 ** max(0, circuit.open_count - 1)),
        )
        circuit.open_until_monotonic = time.monotonic() + delay
    current = circuit.state
    if current != previous:
        control.telemetry.increment(
            "circuit_transition", from_state=previous, to_state=current
        )
