from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from gateway_api import mcp_upstream
from gateway_api import mcp_upstream_session as session_runtime
from gateway_api.mcp_federation_policy import sha256_json
from gateway_api.mcp_federation_runtime import EndpointResolution
from gateway_api.mcp_pinned_transport import PinnedNetworkBackend
from gateway_api.mcp_upstream import UpstreamMcpError, UpstreamMcpManager


def manager() -> UpstreamMcpManager:
    return UpstreamMcpManager(public_base_url="https://gateway.example.test")


def server(
    *,
    origin: str = "gateway",
    transport: str = "streamable_http",
    endpoint_url: str | None = "https://upstream.example.test/mcp",
) -> SimpleNamespace:
    return SimpleNamespace(
        id="server-1",
        origin=origin,
        transport=transport,
        endpoint_url=endpoint_url,
    )


def test_session_runtime_reexports_keep_identity() -> None:
    assert (
        mcp_upstream.UpstreamProtocolHandshake
        is session_runtime.UpstreamProtocolHandshake
    )
    assert (
        mcp_upstream.GatewayUpstreamClientSession
        is session_runtime.GatewayUpstreamClientSession
    )
    assert (
        mcp_upstream.ActiveRemoteRootSession is session_runtime.ActiveRemoteRootSession
    )
    assert (
        mcp_upstream._REMOTE_ROOTS_PROTOCOL_VERSIONS
        is session_runtime._REMOTE_ROOTS_PROTOCOL_VERSIONS
    )


def test_root_digest_is_order_independent_and_preserves_names() -> None:
    roots = [
        {"root_uri_sha256": "b", "root_name": "Two"},
        {"root_uri_sha256": "a", "root_name": "One"},
    ]
    expected = sha256_json(
        [
            {"root_uri_sha256": "a", "root_name": "One"},
            {"root_uri_sha256": "b", "root_name": "Two"},
        ]
    )
    assert session_runtime._remote_root_set_sha256(roots) == expected
    assert session_runtime._remote_root_set_sha256(list(reversed(roots))) == expected
    assert (
        session_runtime._remote_root_set_sha256(
            [{"root_uri_sha256": "a", "root_name": "Another"}]
        )
        != expected
    )


@pytest.mark.parametrize(
    ("origin", "transport"),
    [
        ("thin_client", "streamable_http"),
        ("gateway", "sse"),
        ("gateway", "stdio"),
    ],
)
def test_unsupported_transport_is_rejected_before_network_and_database(
    origin: str, transport: str
) -> None:
    upstream = manager()
    upstream.validate_endpoint = AsyncMock()
    db = MagicMock()

    async def scenario() -> None:
        with pytest.raises(UpstreamMcpError) as error:
            async with upstream._session(
                db, server(origin=origin, transport=transport)
            ):
                raise AssertionError("Unexpected session acceptance")
        assert error.value.code == "MCP_PROTOCOL_MISMATCH"
        assert error.value.http_status == 422

    asyncio.run(scenario())
    upstream.validate_endpoint.assert_not_awaited()
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_missing_upstream_endpoint_fails_before_network_and_database() -> None:
    upstream = manager()
    upstream.validate_endpoint = AsyncMock()
    db = MagicMock()

    async def scenario() -> None:
        with pytest.raises(UpstreamMcpError) as error:
            async with upstream._session(db, server(endpoint_url=None)):
                raise AssertionError("Unexpected session acceptance")
        assert error.value.code == "MCP_SERVER_OFFLINE"

    asyncio.run(scenario())
    upstream.validate_endpoint.assert_not_awaited()
    db.add.assert_not_called()


def test_endpoint_admission_failure_precedes_credentials_and_runtime_persistence() -> (
    None
):
    upstream = manager()
    upstream.validate_endpoint = AsyncMock(
        side_effect=UpstreamMcpError(
            "MCP_SERVER_OFFLINE", "resolution rejected", http_status=422
        )
    )
    upstream.credentials.headers_for_server = AsyncMock()
    db = MagicMock()

    async def scenario() -> None:
        with pytest.raises(UpstreamMcpError) as error:
            async with upstream._session(db, server()):
                raise AssertionError("Unexpected session acceptance")
        assert error.value.message == "resolution rejected"

    asyncio.run(scenario())
    upstream.validate_endpoint.assert_awaited_once_with(
        "https://upstream.example.test/mcp"
    )
    upstream.credentials.headers_for_server.assert_not_awaited()
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_manager_retains_original_async_session_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = (object(), object(), None)
    db = MagicMock()
    target = server()
    upstream = manager()

    def handler(message: object) -> object:
        return message

    calls: list[tuple[object, object, object, object]] = []

    @asynccontextmanager
    async def session_stub(
        controller: object,
        db_arg: object,
        server_arg: object,
        *,
        message_handler: object = None,
    ):
        calls.append((controller, db_arg, server_arg, message_handler))
        yield connection

    monkeypatch.setattr(mcp_upstream, "open_upstream_session", session_stub)

    async def scenario() -> None:
        async with upstream._session(db, target, message_handler=handler) as result:
            assert result is connection

    asyncio.run(scenario())
    assert calls == [(upstream, db, target, handler)]


def test_session_wires_pinned_tcp_transport_before_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _ProbeStop(Exception):
        pass

    captured: dict[str, object] = {}

    class _ProbeClient:
        def __init__(self, **options: object) -> None:
            captured.update(options)

        async def __aenter__(self) -> object:
            raise _ProbeStop()

        async def __aexit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(session_runtime.httpx, "AsyncClient", _ProbeClient)
    resolution = EndpointResolution(
        endpoint="https://upstream.example.test/mcp",
        scheme="https",
        hostname="upstream.example.test",
        port=443,
        addresses=frozenset({"93.184.216.34"}),
    )
    upstream = manager()
    upstream.validate_endpoint = AsyncMock(return_value=resolution)
    upstream.credentials.headers_for_server = AsyncMock(return_value={})
    upstream.configured_gateway_roots = MagicMock(return_value=[])
    upstream.reconcile_configured_gateway_roots = MagicMock()
    upstream._approved_gateway_root_values = MagicMock(return_value=[])
    db = MagicMock()
    target = server()
    target.owner_subject = "tenant-a"
    target.policy_generation = 1
    target.catalog_generation = 1
    target.credential_binding_id = None

    async def scenario() -> None:
        with pytest.raises(UpstreamMcpError) as error:
            async with session_runtime.open_upstream_session(upstream, db, target):
                raise AssertionError("Unexpected upstream session admission")
        assert isinstance(error.value.__cause__, _ProbeStop)

    asyncio.run(scenario())

    transport = captured["transport"]
    assert isinstance(transport, httpx.AsyncHTTPTransport)
    pinned = transport._pool._network_backend
    assert isinstance(pinned, PinnedNetworkBackend)
    assert pinned.resolution is resolution
    assert captured["trust_env"] is False
    assert captured["follow_redirects"] is False
    assert "response" in captured["event_hooks"]
    asyncio.run(transport.aclose())
