from __future__ import annotations

import ipaddress
import ssl
from typing import Any

import httpcore
import httpx

from .mcp_federation_runtime import EndpointResolution


class PinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    def __init__(
        self,
        resolution: EndpointResolution,
        *,
        backend: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        self.resolution = resolution
        self.hostname = resolution.hostname.rstrip(".").encode("idna").decode("ascii").lower()
        self.backend = backend if backend is not None else httpcore.AnyIOBackend()
        self.allowed_addresses = frozenset(
            ipaddress.ip_address(address) for address in resolution.addresses
        )

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        if (
            host.rstrip(".").encode("idna").decode("ascii").lower() != self.hostname
            or port != self.resolution.port
            or not self.allowed_addresses
        ):
            raise httpcore.ConnectError("Unapproved upstream connection destination")

        last_error: httpcore.ConnectError | httpcore.ConnectTimeout | None = None
        for address in sorted(self.resolution.addresses):
            try:
                stream = await self.backend.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc
                continue

            peer = stream.get_extra_info("server_addr")
            try:
                peer_ip = ipaddress.ip_address(
                    str(peer[0] if isinstance(peer, tuple) and peer else peer).split(
                        "%", 1
                    )[0]
                )
            except ValueError:
                peer_ip = None

            if peer_ip not in self.allowed_addresses:
                await stream.aclose()
                raise httpcore.ConnectError("Connected upstream peer is not pinned")
            return stream

        if last_error is not None:
            raise last_error
        raise httpcore.ConnectError("No admitted upstream address is available")

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        raise httpcore.ConnectError("Unix socket transport is not permitted")

    async def sleep(self, seconds: float) -> None:
        await self.backend.sleep(seconds)


def pinned_http_transport(
    resolution: EndpointResolution,
    *,
    limits: httpx.Limits | None = None,
    verify: ssl.SSLContext | str | bool = True,
) -> httpx.AsyncHTTPTransport:
    transport = httpx.AsyncHTTPTransport(
        verify=verify,
        limits=limits if limits is not None else httpx.Limits(),
        trust_env=True,
    )
    pool = getattr(transport, "_pool", None)
    if not isinstance(pool, httpcore.AsyncConnectionPool) or not hasattr(
        pool, "_network_backend"
    ):
        raise RuntimeError("HTTP transport cannot enforce DNS-pinned TCP connections")
    pool._network_backend = PinnedNetworkBackend(resolution)
    return transport


def pinned_oauth_client(
    resolution: EndpointResolution | object,
    endpoint: str,
    *,
    timeout: float,
) -> httpx.AsyncClient:
    if not isinstance(resolution, EndpointResolution) or resolution.endpoint != endpoint:
        raise ValueError("OAuth token endpoint requires exact DNS admission")
    return httpx.AsyncClient(
        timeout=timeout,
        transport=pinned_http_transport(resolution),
        trust_env=False,
        follow_redirects=False,
    )
