from __future__ import annotations

import contextlib
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from sqlalchemy.orm import Session

from .events import emit_event
from .mcp_capability_control_plane import record_capability_snapshot
from .mcp_federation_compat import (
    McpProtocolAdmissionError,
    admit_upstream_discover,
    admit_upstream_initialize,
)
from .mcp_federation_policy import sha256_json
from .mcp_federation_runtime import (
    EndpointResolution,
    FederationBoundaryError,
    FederationTelemetry,
    RecursionContext,
    assert_pinned_peer,
    new_traceparent,
)
from .mcp_pinned_transport import pinned_http_transport
from .mcp_upstream_credential_resolver import UpstreamCredentialResolver
from .mcp_upstream_errors import UpstreamMcpError
from .models import McpRuntimeConnection, McpServer, utcnow


@dataclass(frozen=True, slots=True)
class UpstreamProtocolHandshake:
    protocolVersion: str
    capabilities: types.ServerCapabilities
    instructions: str | None
    source: str


_REMOTE_ROOTS_PROTOCOL_VERSIONS = frozenset(
    {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
)


class GatewayUpstreamClientSession(ClientSession):
    def _build_capabilities(self, version: str) -> types.ClientCapabilities:
        capabilities = super()._build_capabilities(version)
        if version not in _REMOTE_ROOTS_PROTOCOL_VERSIONS:
            return capabilities.model_copy(update={"roots": None})
        return capabilities


@dataclass(slots=True)
class ActiveRemoteRootSession:
    connection_instance_id: str
    owner_subject: str
    server_id: str
    policy_generation: int
    roots: list[dict[str, str]]
    root_set_sha256: str
    session: ClientSession | None = None


def _remote_root_set_sha256(roots: list[dict[str, str]]) -> str:
    return sha256_json(
        [
            {
                "root_uri_sha256": root["root_uri_sha256"],
                "root_name": root["root_name"],
            }
            for root in sorted(roots, key=lambda item: item["root_uri_sha256"])
        ]
    )


class UpstreamSessionHost(Protocol):
    gateway_instance_id: str
    connect_timeout_seconds: float
    max_connections: int
    max_keepalive_connections: int
    credentials: UpstreamCredentialResolver
    telemetry: FederationTelemetry
    _active_remote_root_sessions: dict[str, ActiveRemoteRootSession]

    async def validate_endpoint(
        self, endpoint: str, *, purpose: str = "mcp"
    ) -> EndpointResolution: ...

    def configured_gateway_roots(self, server_id: str) -> list[dict[str, str]]: ...

    def reconcile_configured_gateway_roots(
        self, db: Session, *, server: McpServer
    ) -> Any: ...

    def _approved_gateway_root_values(
        self, db: Session, *, server: McpServer
    ) -> list[dict[str, str]]: ...

    def _scope_upgrade_error(
        self, db: Session, server: McpServer, response: httpx.Response
    ) -> UpstreamMcpError | None: ...


@contextlib.asynccontextmanager
async def open_upstream_session(
    control: UpstreamSessionHost,
    db: Session,
    server: McpServer,
    *,
    message_handler: Callable[[Any], Any] | None = None,
) -> AsyncIterator[tuple[ClientSession, UpstreamProtocolHandshake, str | None]]:
    if server.origin != "gateway" or server.transport != "streamable_http":
        raise UpstreamMcpError(
            "MCP_PROTOCOL_MISMATCH",
            "Web-added upstream runtime supports Streamable HTTP servers only",
            http_status=422,
        )
    if not server.endpoint_url:
        raise UpstreamMcpError(
            "MCP_SERVER_OFFLINE", "Upstream MCP endpoint is not configured"
        )
    resolution = await control.validate_endpoint(server.endpoint_url)
    headers = await control.credentials.headers_for_server(db, server)
    traceparent = new_traceparent()
    headers.update(
        RecursionContext(hop=0, visited=()).outbound_headers(
            control.gateway_instance_id, traceparent
        )
    )
    timeout = httpx.Timeout(
        connect=control.connect_timeout_seconds,
        read=None,
        write=control.connect_timeout_seconds,
        pool=control.connect_timeout_seconds,
    )
    limits = httpx.Limits(
        max_connections=control.max_connections,
        max_keepalive_connections=control.max_keepalive_connections,
    )

    async def validate_peer(response: httpx.Response) -> None:
        try:
            assert_pinned_peer(response, resolution)
        except FederationBoundaryError as exc:
            control.telemetry.increment("dns_rebinding_rejected", outcome=exc.code)
            raise UpstreamMcpError(
                exc.code, exc.message, http_status=exc.http_status
            ) from exc

    connection_id = str(uuid.uuid4())
    configured_roots = control.configured_gateway_roots(server.id)
    control.reconcile_configured_gateway_roots(db, server=server)
    root_values = control._approved_gateway_root_values(db, server=server)
    root_state = ActiveRemoteRootSession(
        connection_instance_id=connection_id,
        owner_subject=server.owner_subject,
        server_id=server.id,
        policy_generation=server.policy_generation,
        roots=root_values,
        root_set_sha256=_remote_root_set_sha256(root_values),
    )

    async def list_roots_callback(_context: Any) -> types.ListRootsResult:
        return types.ListRootsResult(
            roots=[
                types.Root(uri=root["uri"], name=root["root_name"])
                for root in root_state.roots
            ]
        )

    runtime = McpRuntimeConnection(
        id=str(uuid.uuid4()),
        owner_subject=server.owner_subject,
        server_id=server.id,
        connection_instance_id=connection_id,
        supported_transports=["streamable_http"],
        supported_protocol_versions=[],
        state="connecting",
        acknowledged_catalog_generation=server.catalog_generation,
        meta={"credential_binding_configured": bool(server.credential_binding_id)},
        connected_at=utcnow(),
        last_seen_at=utcnow(),
    )
    db.add(runtime)
    db.commit()
    try:
        async with httpx.AsyncClient(  # noqa: SIM117
            headers=headers,
            timeout=timeout,
            limits=limits,
            transport=pinned_http_transport(resolution, limits=limits),
            trust_env=False,
            follow_redirects=False,
            event_hooks={"response": [validate_peer]},
        ) as http_client:
            async with streamable_http_client(
                server.endpoint_url,
                http_client=http_client,
                terminate_on_close=True,
            ) as (read_stream, write_stream):
                async with GatewayUpstreamClientSession(
                    read_stream,
                    write_stream,
                    list_roots_callback=(
                        list_roots_callback if configured_roots else None
                    ),
                    message_handler=message_handler,
                    client_info=types.Implementation(
                        name="chatgpt-mcp-federation-gateway", version="1"
                    ),
                ) as session:
                    try:
                        discovered = await session.discover()
                    except MCPError as exc:
                        if exc.code != -32601:
                            raise UpstreamMcpError(
                                "MCP_PROTOCOL_MISMATCH",
                                "Upstream MCP discovery failed without a legacy fallback signal",
                                http_status=422,
                            ) from exc
                        initialized = await session.initialize()
                        try:
                            capability_admission = admit_upstream_initialize(
                                initialized
                            )
                        except McpProtocolAdmissionError as admission_exc:
                            raise UpstreamMcpError(
                                "MCP_PROTOCOL_MISMATCH",
                                str(admission_exc),
                                http_status=422,
                            ) from admission_exc
                        handshake = UpstreamProtocolHandshake(
                            protocolVersion=capability_admission.protocol_version,
                            capabilities=initialized.capabilities,
                            instructions=initialized.instructions,
                            source="remote_initialize",
                        )
                    else:
                        protocol_version = session.protocol_version
                        if (
                            not isinstance(protocol_version, str)
                            or not protocol_version
                        ):
                            raise UpstreamMcpError(
                                "MCP_PROTOCOL_MISMATCH",
                                "Upstream MCP discovery did not establish a protocol version",
                                http_status=422,
                            )
                        try:
                            capability_admission = admit_upstream_discover(
                                discovered,
                                protocol_version=protocol_version,
                            )
                        except McpProtocolAdmissionError as admission_exc:
                            raise UpstreamMcpError(
                                "MCP_PROTOCOL_MISMATCH",
                                str(admission_exc),
                                http_status=422,
                            ) from admission_exc
                        handshake = UpstreamProtocolHandshake(
                            protocolVersion=capability_admission.protocol_version,
                            capabilities=discovered.capabilities,
                            instructions=discovered.instructions,
                            source="remote_discover",
                        )
                    remote_roots_enabled = bool(configured_roots) and (
                        capability_admission.protocol_version
                        in _REMOTE_ROOTS_PROTOCOL_VERSIONS
                    )
                    if remote_roots_enabled:
                        root_state.roots = control._approved_gateway_root_values(
                            db, server=server
                        )
                        root_state.root_set_sha256 = _remote_root_set_sha256(
                            root_state.roots
                        )
                        root_state.policy_generation = server.policy_generation
                    runtime.state = "online"
                    runtime.supported_protocol_versions = [
                        capability_admission.protocol_version
                    ]
                    runtime.meta = {
                        **dict(runtime.meta or {}),
                        "capability_admission": capability_admission.as_dict(),
                    }
                    runtime.last_seen_at = utcnow()
                    record_capability_snapshot(
                        db,
                        owner_subject=server.owner_subject,
                        server_id=server.id,
                        runtime_connection_id=runtime.id,
                        source=handshake.source,
                        protocol_version=capability_admission.protocol_version,
                        catalog_generation=server.catalog_generation,
                        server_capabilities=handshake.capabilities.model_dump(
                            mode="json",
                            by_alias=True,
                            exclude_none=True,
                        ),
                        client_capabilities=(
                            {"roots": {"listChanged": True}}
                            if remote_roots_enabled
                            else {}
                        ),
                        negotiated_features=capability_admission.as_dict(),
                    )
                    emit_event(
                        db,
                        event_type="gateway.mcp.runtime.connected.v1",
                        actor_subject=server.owner_subject,
                        owner_subject=server.owner_subject,
                        action="mcp.runtime.connected",
                        resource_type="mcp_runtime_connection",
                        resource_id=runtime.id,
                        payload={
                            "runtime_connection_id": runtime.id,
                            "server_id": server.id,
                            "state": "online",
                            "protocol_version": handshake.protocolVersion,
                            "traceparent": traceparent,
                        },
                        commit=False,
                    )
                    db.commit()
                    if remote_roots_enabled:
                        root_state.session = session
                        control._active_remote_root_sessions[connection_id] = root_state
                    control.telemetry.active_connections += 1
                    control.telemetry.increment("runtime_connected", outcome="online")
                    try:
                        yield session, handshake, None
                    finally:
                        if remote_roots_enabled:
                            current = control._active_remote_root_sessions.get(
                                connection_id
                            )
                            if current is root_state:
                                control._active_remote_root_sessions.pop(
                                    connection_id, None
                                )
                            root_state.session = None
                        control.telemetry.active_connections = max(
                            0, control.telemetry.active_connections - 1
                        )
    except UpstreamMcpError:
        runtime.state = "failed"
        runtime.disconnected_at = utcnow()
        runtime.last_seen_at = utcnow()
        db.commit()
        raise
    except httpx.HTTPStatusError as exc:
        runtime.state = "failed"
        runtime.disconnected_at = utcnow()
        runtime.last_seen_at = utcnow()
        db.commit()
        if exc.response.status_code in {401, 403}:
            scope_error = control._scope_upgrade_error(db, server, exc.response)
            if scope_error is not None:
                raise scope_error from exc
            raise UpstreamMcpError(
                "MCP_AUTH_REQUIRED",
                "Upstream MCP authorization was rejected",
                http_status=401,
            ) from exc
        raise UpstreamMcpError(
            "MCP_SERVER_OFFLINE",
            "Upstream MCP HTTP request failed",
            retryable=exc.response.status_code >= 500,
        ) from exc
    except (httpx.HTTPError, OSError) as exc:
        runtime.state = "failed"
        runtime.disconnected_at = utcnow()
        runtime.last_seen_at = utcnow()
        db.commit()
        raise UpstreamMcpError(
            "MCP_SERVER_OFFLINE",
            "Upstream MCP server is unreachable",
            retryable=True,
        ) from exc
    except BaseExceptionGroup as exc:
        upstream_error = _find_upstream_error(exc)
        runtime.state = "failed"
        runtime.disconnected_at = utcnow()
        runtime.last_seen_at = utcnow()
        db.commit()
        if upstream_error is not None:
            raise upstream_error from exc
        raise UpstreamMcpError(
            "MCP_SERVER_OFFLINE",
            "Upstream MCP session closed with grouped transport errors",
            retryable=True,
        ) from exc
    except MCPError as exc:
        runtime.state = "failed"
        runtime.disconnected_at = utcnow()
        runtime.last_seen_at = utcnow()
        db.commit()
        raise UpstreamMcpError(
            "MCP_PROTOCOL_MISMATCH", "Upstream MCP protocol negotiation failed"
        ) from exc
    except Exception as exc:
        runtime.state = "failed"
        runtime.disconnected_at = utcnow()
        runtime.last_seen_at = utcnow()
        db.commit()
        raise UpstreamMcpError(
            "MCP_SERVER_OFFLINE",
            "Upstream MCP session failed",
            retryable=True,
        ) from exc
    finally:
        if runtime.state == "online":
            runtime.state = "closed"
            runtime.disconnected_at = utcnow()
            runtime.last_seen_at = utcnow()
            emit_event(
                db,
                event_type="gateway.mcp.runtime.disconnected.v1",
                actor_subject=server.owner_subject,
                owner_subject=server.owner_subject,
                action="mcp.runtime.disconnected",
                resource_type="mcp_runtime_connection",
                resource_id=runtime.id,
                payload={
                    "runtime_connection_id": runtime.id,
                    "server_id": server.id,
                    "state": "closed",
                    "traceparent": traceparent,
                },
                commit=False,
            )
            db.commit()
            control.telemetry.increment("runtime_disconnected", outcome="closed")


def _find_upstream_error(error: BaseExceptionGroup) -> UpstreamMcpError | None:
    for nested in error.exceptions:
        if isinstance(nested, UpstreamMcpError):
            return nested
        if isinstance(nested, BaseExceptionGroup):
            found = _find_upstream_error(nested)
            if found is not None:
                return found
    return None
