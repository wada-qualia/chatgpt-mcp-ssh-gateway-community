from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpcore
import httpx
import pytest
from gateway_api.mcp_federation_runtime import EndpointResolution, assert_pinned_peer
from gateway_api.mcp_pinned_transport import PinnedNetworkBackend, pinned_http_transport


class _FakeStream(httpcore.AsyncNetworkStream):
    def __init__(self, peer: str | None) -> None:
        self.peer = peer
        self.closed = False

    def get_extra_info(self, info: str) -> Any:
        if info == "server_addr" and self.peer is not None:
            return (self.peer, 443)
        return None

    async def aclose(self) -> None:
        self.closed = True


class _FakeBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, peer: str | None, *, fail: frozenset[str] = frozenset()) -> None:
        self.peer = peer
        self.fail = fail
        self.attempts: list[tuple[str, int]] = []
        self.streams: list[_FakeStream] = []

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        self.attempts.append((host, port))
        if host in self.fail:
            raise httpcore.ConnectError("Connection failed")
        stream = _FakeStream(self.peer)
        self.streams.append(stream)
        return stream


def _resolution(
    addresses: frozenset[str] = frozenset({"93.184.216.34"}),
    *,
    port: int = 443,
) -> EndpointResolution:
    return EndpointResolution(
        endpoint=f"https://pinned.example.test:{port}/mcp",
        scheme="https",
        hostname="pinned.example.test",
        port=port,
        addresses=addresses,
    )


@pytest.mark.parametrize(
    ("host", "port"),
    [
        ("rebound.example.test", 443),
        ("pinned.example.test", 8443),
        ("127.0.0.1", 443),
    ],
)
def test_mismatched_origin_is_rejected_before_tcp(host: str, port: int) -> None:
    connector = _FakeBackend("93.184.216.34")
    backend = PinnedNetworkBackend(_resolution(), backend=connector)
    with pytest.raises(httpcore.ConnectError):
        asyncio.run(backend.connect_tcp(host, port))
    assert connector.attempts == []


def test_only_admitted_ip_is_dialed_without_second_hostname_resolution() -> None:
    connector = _FakeBackend("93.184.216.34")
    backend = PinnedNetworkBackend(_resolution(), backend=connector)
    stream = asyncio.run(backend.connect_tcp("pinned.example.test", 443))
    assert connector.attempts == [("93.184.216.34", 443)]
    assert stream is connector.streams[0]


@pytest.mark.parametrize("peer", ["10.0.0.5", None, "127.0.0.1", "not-an-ip"])
def test_unapproved_or_unverifiable_tcp_peer_is_closed_before_request(
    peer: str | None,
) -> None:
    connector = _FakeBackend(peer)
    backend = PinnedNetworkBackend(_resolution(), backend=connector)
    with pytest.raises(httpcore.ConnectError):
        asyncio.run(backend.connect_tcp("pinned.example.test", 443))
    assert connector.attempts == [("93.184.216.34", 443)]
    assert connector.streams[0].closed


def test_retry_uses_only_prevalidated_ip_addresses() -> None:
    connector = _FakeBackend(
        "93.184.216.35", fail=frozenset({"93.184.216.34"})
    )
    backend = PinnedNetworkBackend(
        _resolution(frozenset({"93.184.216.35", "93.184.216.34"})),
        backend=connector,
    )
    asyncio.run(backend.connect_tcp("pinned.example.test", 443))
    assert connector.attempts == [
        ("93.184.216.34", 443),
        ("93.184.216.35", 443),
    ]


def test_streamable_http_transport_preserves_host_while_dialing_pinned_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")

    async def scenario() -> None:
        requests: list[bytes] = []

        async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            requests.append(await reader.readuntil(b"\r\n\r\n"))
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(handle, host="127.0.0.1", port=0)
        try:
            port = server.sockets[0].getsockname()[1]
            resolution = EndpointResolution(
                endpoint=f"http://unresolvable.invalid:{port}/mcp",
                scheme="http",
                hostname="unresolvable.invalid",
                port=port,
                addresses=frozenset({"127.0.0.1"}),
            )

            async def verify(response: httpx.Response) -> None:
                assert_pinned_peer(response, resolution)

            async with httpx.AsyncClient(
                transport=pinned_http_transport(resolution),
                trust_env=False,
                event_hooks={"response": [verify]},
            ) as client:
                response = await client.get(resolution.endpoint)
            assert response.status_code == 200
            assert response.text == "OK"
            assert len(requests) == 1
            assert f"host: unresolvable.invalid:{port}".encode() in requests[0].lower()
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(scenario())


def test_tls_certificate_and_sni_keep_original_hostname(
    tmp_path: Path,
) -> None:
    import ssl
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    hostname = "pinned.example.test"
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(hostname)]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "trusted-ca.pem"
    key_path = tmp_path / "ephemeral-key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )

    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(str(cert_path), str(key_path))
    client_context = ssl.create_default_context(cafile=str(cert_path))
    sni_names: list[str | None] = []
    requests: list[bytes] = []

    def capture_sni(
        _socket: object, name: str | None, _context: ssl.SSLContext
    ) -> None:
        sni_names.append(name)

    server_context.set_servername_callback(capture_sni)

    async def scenario() -> None:
        async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            requests.append(await reader.readuntil(b"\r\n\r\n"))
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(
            handle, host="127.0.0.1", port=0, ssl=server_context
        )
        try:
            port = server.sockets[0].getsockname()[1]
            resolution = EndpointResolution(
                endpoint=f"https://{hostname}:{port}/mcp",
                scheme="https",
                hostname=hostname,
                port=port,
                addresses=frozenset({"127.0.0.1"}),
            )

            async def verify(response: httpx.Response) -> None:
                assert_pinned_peer(response, resolution)

            async with httpx.AsyncClient(
                transport=pinned_http_transport(resolution, verify=client_context),
                trust_env=False,
                event_hooks={"response": [verify]},
            ) as client:
                response = await client.get(resolution.endpoint)
            assert response.status_code == 200
            assert response.text == "OK"
            assert sni_names == [hostname]
            assert len(requests) == 1
            assert f"host: {hostname}:{port}".encode() in requests[0].lower()
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(scenario())


def test_idna_hostname_matches_the_original_resolved_origin() -> None:
    connector = _FakeBackend("93.184.216.34")
    resolution = EndpointResolution(
        endpoint="https://b\u00fccher.example.test/mcp",
        scheme="https",
        hostname="b\u00fccher.example.test",
        port=443,
        addresses=frozenset({"93.184.216.34"}),
    )
    backend = PinnedNetworkBackend(resolution, backend=connector)
    asyncio.run(backend.connect_tcp("xn--bcher-kva.example.test", 443))
    assert connector.attempts == [("93.184.216.34", 443)]


def test_all_allowed_connect_attempts_fail_without_dns_fallback() -> None:
    connector = _FakeBackend(
        "93.184.216.34", fail=frozenset({"93.184.216.34"})
    )
    backend = PinnedNetworkBackend(_resolution(), backend=connector)
    with pytest.raises(httpcore.ConnectError, match="Connection failed"):
        asyncio.run(backend.connect_tcp("pinned.example.test", 443))
    assert connector.attempts == [("93.184.216.34", 443)]


def test_empty_dns_admission_is_rejected_before_network() -> None:
    connector = _FakeBackend(None)
    backend = PinnedNetworkBackend(_resolution(frozenset()), backend=connector)
    with pytest.raises(httpcore.ConnectError, match="Unapproved upstream"):
        asyncio.run(backend.connect_tcp("pinned.example.test", 443))
    assert connector.attempts == []


def test_ipv6_peer_normalization_accepts_equivalent_approved_address() -> None:
    connector = _FakeBackend("2001:db8::1")
    backend = PinnedNetworkBackend(
        _resolution(frozenset({"2001:0db8::1"})), backend=connector
    )
    asyncio.run(backend.connect_tcp("pinned.example.test", 443))
    assert connector.attempts == [("2001:0db8::1", 443)]


def test_unix_socket_transport_is_never_accepted() -> None:
    backend = PinnedNetworkBackend(_resolution(), backend=_FakeBackend(None))
    with pytest.raises(httpcore.ConnectError, match="not permitted"):
        asyncio.run(backend.connect_unix_socket("/tmp/unauthorized-mcp.sock"))


def test_transport_sleep_uses_explicit_backend() -> None:
    calls: list[float] = []

    class _SleepBackend(_FakeBackend):
        async def sleep(self, seconds: float) -> None:
            calls.append(seconds)

    backend = PinnedNetworkBackend(
        _resolution(), backend=_SleepBackend("93.184.216.34")
    )
    asyncio.run(backend.sleep(0.125))
    assert calls == [0.125]


def test_unsupported_httpx_pool_layout_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _UnsupportedTransport:
        def __init__(self, **_kwargs: object) -> None:
            self._pool = object()

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", _UnsupportedTransport)
    with pytest.raises(RuntimeError, match="cannot enforce DNS-pinned"):
        pinned_http_transport(_resolution())


@pytest.mark.parametrize(
    ("resolution", "url"),
    [
        (_resolution(), "https://pinned.example.test:444/mcp"),
        (_resolution(), "https://pinned.example.test:443/other"),
        (object(), "https://pinned.example.test:443/mcp"),
    ],
)
def test_oauth_pinned_client_rejects_missing_or_mismatched_dns_admission(
    resolution: object, url: str
) -> None:
    from gateway_api.mcp_pinned_transport import pinned_oauth_client

    with pytest.raises(ValueError, match="exact DNS admission"):
        pinned_oauth_client(resolution, url, timeout=2)


def test_oauth_pinned_client_enforces_transport_and_no_ambient_proxy() -> None:
    from gateway_api.mcp_pinned_transport import pinned_oauth_client

    resolution = _resolution()
    client = pinned_oauth_client(resolution, resolution.endpoint, timeout=2)
    assert isinstance(client, httpx.AsyncClient)
    assert client.follow_redirects is False
    assert isinstance(client._transport, httpx.AsyncHTTPTransport)
    assert isinstance(client._transport._pool._network_backend, PinnedNetworkBackend)
    assert client._transport._pool._network_backend.resolution is resolution
    asyncio.run(client.aclose())
