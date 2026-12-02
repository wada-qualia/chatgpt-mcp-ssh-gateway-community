from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from mcp import types
from mcp_types import REQUEST_TIMEOUT

from gateway_api import mcp_upstream_call_lifecycle as lifecycle
from gateway_api.mcp_upstream import CircuitState, UpstreamMcpError, UpstreamMcpManager


def manager(**kwargs: object) -> UpstreamMcpManager:
    return UpstreamMcpManager(
        public_base_url="https://gateway.example.test",
        **kwargs,
    )


def server(
    *,
    id: str = "server-1",
    owner_subject: str = "tenant-a",
    status: str = "online",
) -> SimpleNamespace:
    return SimpleNamespace(
        id=id,
        owner_subject=owner_subject,
        status=status,
    )


def test_circuit_state_retains_original_type_identity() -> None:
    assert CircuitState is lifecycle.CircuitState
    assert manager().circuit_state("unknown") == "closed"


def test_emergency_control_denies_before_quota_allocation() -> None:
    service = manager(federation_enabled=False)

    async def scenario() -> None:
        with pytest.raises(UpstreamMcpError) as failure:
            async with service._bounded(server()):
                raise AssertionError("Unexpected acceptance")
        assert failure.value.code == "MCP_FEDERATION_DISABLED"
        assert failure.value.http_status == 503

    asyncio.run(scenario())
    assert "server-1" not in service._circuits


def test_disabled_upstream_denied_before_quota_allocation() -> None:
    service = manager()

    async def scenario() -> None:
        with pytest.raises(UpstreamMcpError) as failure:
            async with service._bounded(server(status="disabled")):
                raise AssertionError("Unexpected acceptance")
        assert failure.value.code == "MCP_SERVER_DISABLED"
        assert failure.value.http_status == 409

    asyncio.run(scenario())
    assert "server-1" not in service._circuits


def test_server_rate_limit_preserves_http_retryability() -> None:
    service = manager(
        calls_per_minute_per_server=1,
        calls_per_minute_per_tenant=100,
    )

    async def scenario() -> None:
        async with service._bounded(server()):
            assert service.telemetry.active_calls == 1
        with pytest.raises(UpstreamMcpError) as failure:
            async with service._bounded(server()):
                raise AssertionError("Unexpected acceptance")
        assert failure.value.code == "MCP_QUOTA_EXCEEDED"
        assert failure.value.retryable is True
        assert failure.value.http_status == 429

    asyncio.run(scenario())
    assert service.telemetry.active_calls == 0


def test_tenant_rate_limit_blocks_different_servers_of_same_owner() -> None:
    service = manager(
        calls_per_minute_per_server=10,
        calls_per_minute_per_tenant=1,
    )

    async def scenario() -> None:
        async with service._bounded(server(id="first")):
            pass
        with pytest.raises(UpstreamMcpError) as failure:
            async with service._bounded(server(id="second")):
                raise AssertionError("Unexpected acceptance")
        assert failure.value.code == "MCP_QUOTA_EXCEEDED"

    asyncio.run(scenario())
    assert service.telemetry.active_calls == 0


def test_half_open_allows_one_probe_and_releases_after_exit() -> None:
    service = manager(
        circuit_failure_threshold=1,
        calls_per_minute_per_server=20,
        calls_per_minute_per_tenant=20,
    )
    service._circuits["server-1"] = CircuitState(failures=1)

    async def scenario() -> None:
        async with service._bounded(server()):
            assert service._circuits["server-1"].half_open_probe_active
            with pytest.raises(UpstreamMcpError) as failure:
                async with service._bounded(server()):
                    raise AssertionError("Unexpected concurrent half-open probe")
            assert failure.value.code == "MCP_SERVER_OFFLINE"
            assert failure.value.http_status == 503
        assert not service._circuits["server-1"].half_open_probe_active

    asyncio.run(scenario())
    assert service.telemetry.active_calls == 0


def test_circuit_failure_and_success_preserve_shared_manager_state() -> None:
    service = manager(
        circuit_failure_threshold=1,
        circuit_open_seconds=1,
        circuit_max_open_seconds=8,
    )
    error = UpstreamMcpError("MCP_SERVER_OFFLINE", "offline", retryable=True)
    service._record_failure("server-1", error)
    assert service.circuit_state("server-1") == "open"
    assert service._circuits["server-1"].last_error_code == "MCP_SERVER_OFFLINE"
    service._record_success("server-1")
    assert service.circuit_state("server-1") == "closed"


def test_terminal_call_preserves_sdk_result_and_tool_args() -> None:
    service = manager()
    result = types.CallToolResult(content=[types.TextContent(type="text", text="ok")])
    call_tool = AsyncMock(return_value=result)
    session = SimpleNamespace(call_tool=call_tool)

    async def scenario() -> None:
        received = await service._call_with_protocol_timeout(
            session,
            "hello",
            {"value": 4},
            2.5,
            meta={"trace": "test"},
        )
        assert received is result
        await asyncio.sleep(0)

    asyncio.run(scenario())
    call_tool.assert_awaited_once_with(
        "hello",
        {"value": 4},
        read_timeout_seconds=2.5,
        meta={"trace": "test"},
    )
    assert not service._active_calls


def test_nonterminal_call_fails_with_protocol_mismatch() -> None:
    service = manager()
    session = SimpleNamespace(call_tool=AsyncMock(return_value={"unexpected": 1}))

    async def scenario() -> None:
        with pytest.raises(UpstreamMcpError) as failure:
            await service._call_with_protocol_timeout(session, "hello", {}, 1)
        assert failure.value.code == "MCP_PROTOCOL_MISMATCH"

    asyncio.run(scenario())


def test_cancelled_protocol_call_preserves_499_mapping() -> None:
    service = manager()
    session = SimpleNamespace(call_tool=AsyncMock(side_effect=asyncio.CancelledError()))

    async def scenario() -> None:
        with pytest.raises(UpstreamMcpError) as failure:
            await service._call_with_protocol_timeout(session, "hello", {}, 1)
        assert failure.value.code == "MCP_CALL_CANCELLED"
        assert failure.value.http_status == 499

    asyncio.run(scenario())


def test_timeout_protocol_error_preserves_unknown_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeMCPError(Exception):
        def __init__(self, code: int, message: str) -> None:
            self.code = code
            self.message = message
            super().__init__(message)

    monkeypatch.setattr(lifecycle, "MCPError", FakeMCPError)
    service = manager()
    session = SimpleNamespace(
        call_tool=AsyncMock(side_effect=FakeMCPError(REQUEST_TIMEOUT, "timeout"))
    )

    async def scenario() -> None:
        with pytest.raises(UpstreamMcpError) as failure:
            await service._call_with_protocol_timeout(session, "hello", {}, 1)
        assert failure.value.code == "MCP_CALL_TIMEOUT"
        assert failure.value.http_status == 504
        assert failure.value.unknown_outcome is True
        assert failure.value.retryable is False

    asyncio.run(scenario())
