from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from gateway_api import mcp_upstream
from gateway_api.mcp_federation_runtime import (
    EndpointResolution,
    FederationBoundaryError,
)
from gateway_api.mcp_upstream import UpstreamMcpError, UpstreamMcpManager
from gateway_api.mcp_upstream_endpoint_policy import (
    configured_trusted_internal_origin,
    endpoint_allowances,
    endpoint_origin,
    resolve_upstream_endpoint,
    resource_audience_error,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://MCP.Example/mcp", ("https", "mcp.example", 443)),
        ("http://MCP.Example/mcp", ("http", "mcp.example", 80)),
        ("https://MCP.Example:8443/mcp", ("https", "mcp.example", 8443)),
        ("https://[::1]:9443/mcp", ("https", "::1", 9443)),
        ("file:///tmp/mcp", None),
        ("https:///missing-host", None),
        ("https://mcp.example:invalid/mcp", None),
    ],
)
def test_endpoint_origin_normalizes_http_origins(
    value: str, expected: tuple[str, str, int] | None
) -> None:
    assert endpoint_origin(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "http://localhost:8890/mcp",
        "http://user@localhost:8890",
        "http://localhost:8890/?access=1",
        "http://localhost:8890/#fragment",
        "file:///localhost",
        "http://localhost:invalid",
        "",
    ],
)
def test_trusted_internal_requires_exact_origin(value: str) -> None:
    with pytest.raises(ValueError, match="absolute HTTP"):
        configured_trusted_internal_origin(value)


def test_trusted_internal_origin_canonicalizes_host_and_port() -> None:
    assert configured_trusted_internal_origin("http://LOCALHOST:8890/") == (
        "http",
        "localhost",
        8890,
    )


@pytest.mark.parametrize(
    ("endpoint", "allowances"),
    [
        ("http://localhost:8890/mcp", (True, True)),
        ("http://LOCALHOST:8890/other", (True, True)),
        ("http://localhost:8891/mcp", (False, False)),
        ("https://localhost:8890/mcp", (False, False)),
        ("http://example.test:8890/mcp", (False, False)),
    ],
)
def test_trusted_origin_never_relaxes_other_hosts_or_ports(
    endpoint: str, allowances: tuple[bool, bool]
) -> None:
    assert (
        endpoint_allowances(
            endpoint,
            trusted_internal_origins={("http", "localhost", 8890)},
            allow_private_networks=False,
            allow_insecure_http=False,
        )
        == allowances
    )


def test_global_allowances_remain_independent_of_trusted_origins() -> None:
    assert endpoint_allowances(
        "http://other.example/mcp",
        trusted_internal_origins=set(),
        allow_private_networks=True,
        allow_insecure_http=False,
    ) == (True, False)


def test_resolve_upstream_endpoint_forwards_exact_security_options() -> None:
    resolution = EndpointResolution(
        endpoint="http://localhost:8890/mcp",
        scheme="http",
        hostname="localhost",
        port=8890,
        addresses=frozenset({"127.0.0.1"}),
    )
    resolver = AsyncMock(return_value=resolution)
    result = asyncio.run(
        resolve_upstream_endpoint(
            resolution.endpoint,
            public_base_url="https://gateway.example",
            trusted_internal_origins={("http", "localhost", 8890)},
            allow_private_networks=False,
            allow_insecure_http=False,
            resolver=resolver,
        )
    )
    assert result is resolution
    resolver.assert_awaited_once_with(
        resolution.endpoint,
        public_base_url="https://gateway.example",
        allow_private_networks=True,
        allow_insecure_http=True,
    )


@pytest.mark.parametrize(
    ("audience", "error"),
    [
        ("file:///resource", "absolute HTTP resource URL"),
        ("not-a-url", "absolute HTTP resource URL"),
        ("https://another.example/mcp", "does not match"),
        ("https://upstream.example:8443/mcp", "does not match"),
        ("http://upstream.example/mcp", "does not match"),
    ],
)
def test_resource_audience_rejects_invalid_or_cross_origin(
    audience: str, error: str
) -> None:
    assert error in str(
        resource_audience_error("https://upstream.example/mcp", audience)
    )


def test_resource_audience_allows_same_origin_with_other_path() -> None:
    assert (
        resource_audience_error(
            "https://UPSTREAM.Example:443/mcp",
            "https://upstream.example/oauth/resource?scope=read",
        )
        is None
    )


def test_manager_rejects_cross_origin_audience_with_original_error() -> None:
    with pytest.raises(UpstreamMcpError) as error:
        UpstreamMcpManager.validate_resource_audience(
            "https://upstream.example/mcp", "https://attacker.example/resource"
        )
    assert error.value.code == "MCP_AUTH_REQUIRED"
    assert error.value.http_status == 401
    assert (
        error.value.message
        == "OAuth token audience does not match the upstream resource origin"
    )


def test_manager_preserves_endpoint_boundary_error_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def reject(*args: object, **kwargs: object) -> EndpointResolution:
        raise FederationBoundaryError(
            "MCP_SERVER_OFFLINE", "resolution refused", http_status=503
        )

    monkeypatch.setattr(mcp_upstream, "resolve_endpoint", reject)
    manager = UpstreamMcpManager(public_base_url="https://gateway.example")
    with pytest.raises(UpstreamMcpError) as error:
        asyncio.run(
            manager.validate_endpoint(
                "https://upstream.example/mcp", purpose="oauth_issuer"
            )
        )
    assert error.value.code == "MCP_SERVER_OFFLINE"
    assert error.value.http_status == 503
    assert error.value.retryable is True
    assert error.value.message == "oauth_issuer: resolution refused"


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://upstream.example:invalid/mcp",
        "https://upstream.example:99999/mcp",
        "https://[::1/mcp",
    ],
)
def test_manager_rejects_malformed_upstream_endpoint_without_unhandled_exception(
    endpoint: str,
) -> None:
    manager = UpstreamMcpManager(public_base_url="https://gateway.example")
    with pytest.raises(UpstreamMcpError) as error:
        asyncio.run(manager.validate_endpoint(endpoint))
    assert error.value.code == "MCP_PROTOCOL_MISMATCH"


@pytest.mark.parametrize(
    ("endpoint", "audience"),
    [
        ("https://upstream.example/mcp", "https://upstream.example:invalid/resource"),
        ("https://upstream.example/mcp", "https://upstream.example:99999/resource"),
        ("https://upstream.example/mcp", "https://[::1/resource"),
        ("https://upstream.example:invalid/mcp", "https://upstream.example/resource"),
    ],
)
def test_manager_rejects_malformed_oauth_resource_audience_without_unhandled_exception(
    endpoint: str, audience: str
) -> None:
    with pytest.raises(UpstreamMcpError) as error:
        UpstreamMcpManager.validate_resource_audience(endpoint, audience)
    assert error.value.code == "MCP_AUTH_REQUIRED"
    assert error.value.http_status == 401
