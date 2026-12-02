from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection
from urllib.parse import urlparse

from .mcp_federation_runtime import EndpointResolution


def default_port(scheme: str) -> int:
    return 443 if scheme == "https" else 80


def endpoint_origin(value: str) -> tuple[str, str, int] | None:
    try:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        port = parsed.port or default_port(parsed.scheme)
    except ValueError:
        return None
    return (parsed.scheme, parsed.hostname.lower(), port)


def configured_trusted_internal_origin(value: str) -> tuple[str, str, int]:
    parsed = urlparse(value)
    origin = endpoint_origin(value)
    if (
        origin is None
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "Trusted internal MCP endpoints must be absolute HTTP(S) origins without path, credentials, query or fragment"
        )
    return origin


def endpoint_allowances(
    endpoint: str,
    *,
    trusted_internal_origins: Collection[tuple[str, str, int]],
    allow_private_networks: bool,
    allow_insecure_http: bool,
) -> tuple[bool, bool]:
    trusted_internal = endpoint_origin(endpoint) in trusted_internal_origins
    return (
        allow_private_networks or trusted_internal,
        allow_insecure_http or trusted_internal,
    )


async def resolve_upstream_endpoint(
    endpoint: str,
    *,
    public_base_url: str,
    trusted_internal_origins: Collection[tuple[str, str, int]],
    allow_private_networks: bool,
    allow_insecure_http: bool,
    resolver: Callable[..., Awaitable[EndpointResolution]],
) -> EndpointResolution:
    private_allowed, insecure_allowed = endpoint_allowances(
        endpoint,
        trusted_internal_origins=trusted_internal_origins,
        allow_private_networks=allow_private_networks,
        allow_insecure_http=allow_insecure_http,
    )
    return await resolver(
        endpoint,
        public_base_url=public_base_url,
        allow_private_networks=private_allowed,
        allow_insecure_http=insecure_allowed,
    )


def resource_audience_error(endpoint: str, audience: str) -> str | None:
    try:
        endpoint_url = urlparse(endpoint)
        audience_url = urlparse(audience)
        if audience_url.scheme not in {"http", "https"} or not audience_url.hostname:
            return "OAuth resource audience must be an absolute HTTP resource URL"
        if endpoint_url.scheme not in {"http", "https"} or not endpoint_url.hostname:
            return "Upstream endpoint must be an absolute HTTP resource URL"
        endpoint_origin_value = (
            endpoint_url.scheme,
            endpoint_url.hostname.lower(),
            endpoint_url.port or default_port(endpoint_url.scheme),
        )
        audience_origin_value = (
            audience_url.scheme,
            audience_url.hostname.lower(),
            audience_url.port or default_port(audience_url.scheme),
        )
    except ValueError:
        return "OAuth resource audience or upstream endpoint URL is malformed"
    if endpoint_origin_value != audience_origin_value:
        return "OAuth token audience does not match the upstream resource origin"
    return None
