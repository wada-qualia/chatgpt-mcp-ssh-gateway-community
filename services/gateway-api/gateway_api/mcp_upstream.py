from __future__ import annotations

import asyncio
import contextlib
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any
from urllib.parse import urlencode

import httpx
from mcp import ClientSession, types
from mcp.shared.exceptions import MCPError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .events import emit_event
from .mcp_federation import (
    get_server,
    reconcile_catalog_snapshot,
)
from .mcp_federation_policy import sha256_json
from .mcp_federation_runtime import (
    EndpointResolution,
    FederationBoundaryError,
    FederationTelemetry,
    SlidingWindowLimiter,
    normalize_instance_id,
    resolve_endpoint,
)
from . import mcp_upstream_catalog as _catalog_module
from . import mcp_upstream_invocation as _invocation_module
from .mcp_upstream_call_lifecycle import (
    CircuitState,
    bounded_upstream_call,
    call_with_protocol_timeout,
    record_upstream_failure,
    record_upstream_success,
)
from .mcp_upstream_credential_resolver import UpstreamCredentialResolver
from .mcp_upstream_endpoint_policy import (
    configured_trusted_internal_origin as _configured_trusted_internal_origin,
    resolve_upstream_endpoint,
    resource_audience_error,
)
from .mcp_upstream_errors import UpstreamMcpError
from . import mcp_upstream_session as _upstream_session_module
from .mcp_upstream_session import (
    ActiveRemoteRootSession,
    UpstreamProtocolHandshake,
    _remote_root_set_sha256,
    open_upstream_session,
)
from .mcp_prompt_federation import (
    McpPromptFederationError,
    normalize_completion_result,
    normalize_prompt_descriptor,
    normalize_prompt_get_result,
    reconcile_prompt_catalog,
    validate_completion_request,
    validate_prompt_arguments,
)
from .mcp_resource_federation import (
    McpResourceFederationError,
    normalize_resource_descriptor,
    normalize_resource_read_result,
    reconcile_resource_catalog,
    record_resource_content_revision,
    resolve_live_resource_uri,
    resource_provenance,
)
from .mcp_root_federation import (
    McpRootFederationError,
    approved_gateway_root_values,
    approved_root_grants,
    normalize_gateway_root_candidate,
    reconcile_gateway_root_candidates,
    thin_root_sync_payload,
)
from .mcp_rich_fidelity import (
    sanitize_server_instructions,
)
from .models import (
    McpCapabilityEntity,
    McpCapabilityEntityRevision,
    McpCredentialBinding,
    McpInvocation,
    McpRuntimeConnection,
    McpServer,
    McpTool,
    utcnow,
)
from .thin_client_control import (
    ThinClientConnectionManager,
    ThinClientMcpError,
    thin_client_manager,
)

GatewayUpstreamClientSession = _upstream_session_module.GatewayUpstreamClientSession
_REMOTE_ROOTS_PROTOCOL_VERSIONS = _upstream_session_module._REMOTE_ROOTS_PROTOCOL_VERSIONS
_find_upstream_error = _upstream_session_module._find_upstream_error

_BEARER_SCOPE_PARAMETER = re.compile(
    r'(?:^|,)\s*scope=(?:"([^"\\]{0,2000})"|([^,\s]{1,2000}))',
    re.IGNORECASE,
)
_SCOPE_TOKEN = re.compile(r"^[\x21\x23-\x5B\x5D-\x7E]{1,160}$")


def _bearer_challenge_scopes(value: str | None) -> list[str]:
    if (
        not value
        or len(value) > 4096
        or not value.lstrip().lower().startswith("bearer")
    ):
        return []
    match = _BEARER_SCOPE_PARAMETER.search(value)
    if match is None:
        return []
    raw = match.group(1) if match.group(1) is not None else match.group(2)
    scopes: list[str] = []
    for scope in raw.split():
        if not _SCOPE_TOKEN.fullmatch(scope):
            return []
        if scope not in scopes:
            scopes.append(scope)
        if len(scopes) > 100:
            return []
    return scopes


UpstreamCallResult = _invocation_module.UpstreamCallResult
_redact_structure = _invocation_module._redact_structure


_sdk_resource_descriptor = _catalog_module._sdk_resource_descriptor
_sdk_prompt_descriptor = _catalog_module._sdk_prompt_descriptor
_list_session_prompt_catalog = _catalog_module._list_session_prompt_catalog
_record_upstream_catalog_change_notification = (
    _catalog_module._record_upstream_catalog_change_notification
)
_list_session_prompt_catalog_stable = _catalog_module._list_session_prompt_catalog_stable
_list_session_resource_catalog = _catalog_module._list_session_resource_catalog

class UpstreamMcpManager:
    def __init__(
        self,
        *,
        public_base_url: str,
        allow_private_networks: bool = False,
        allow_insecure_http: bool = False,
        trusted_internal_endpoints: set[str] | list[str] | tuple[str, ...] = (),
        connect_timeout_seconds: float = 10.0,
        call_timeout_seconds: float = 30.0,
        cancellation_grace_seconds: float = 3.0,
        max_concurrency_per_server: int = 4,
        max_concurrency_per_tenant: int = 16,
        calls_per_minute_per_server: int = 120,
        calls_per_minute_per_tenant: int = 600,
        max_connections: int = 32,
        max_keepalive_connections: int = 8,
        circuit_failure_threshold: int = 3,
        circuit_open_seconds: float = 30.0,
        circuit_max_open_seconds: float = 300.0,
        federation_enabled: bool = True,
        federation_writes_paused: bool = False,
        pilot_owner_subjects: set[str] | list[str] | tuple[str, ...] = (),
        gateway_instance_id: str = "gateway-local",
        max_federation_hops: int = 4,
        catalog_stale_after_seconds: int = 3600,
        max_result_bytes: int = 1_000_000,
        max_text_bytes: int = 512_000,
        max_content_items: int = 16,
        max_catalog_tools: int = 500,
        thin_client_transport: ThinClientConnectionManager | None = None,
        gateway_roots_by_server: dict[str, list[dict[str, str]]] | None = None,
    ) -> None:
        self.public_base_url = public_base_url.rstrip("/")
        self.allow_private_networks = allow_private_networks
        self.allow_insecure_http = allow_insecure_http
        self.trusted_internal_origins = {
            _configured_trusted_internal_origin(str(endpoint).strip())
            for endpoint in trusted_internal_endpoints
            if str(endpoint).strip()
        }
        self.connect_timeout_seconds = connect_timeout_seconds
        self.call_timeout_seconds = call_timeout_seconds
        self.cancellation_grace_seconds = cancellation_grace_seconds
        self.max_concurrency_per_server = max(1, int(max_concurrency_per_server))
        self.max_concurrency_per_tenant = max(1, int(max_concurrency_per_tenant))
        self.calls_per_minute_per_server = max(0, int(calls_per_minute_per_server))
        self.calls_per_minute_per_tenant = max(0, int(calls_per_minute_per_tenant))
        self.max_connections = max(1, int(max_connections))
        self.max_keepalive_connections = max(0, int(max_keepalive_connections))
        self.circuit_failure_threshold = max(1, int(circuit_failure_threshold))
        self.circuit_open_seconds = max(0.1, float(circuit_open_seconds))
        self.circuit_max_open_seconds = max(
            self.circuit_open_seconds, float(circuit_max_open_seconds)
        )
        self.federation_enabled = bool(federation_enabled)
        self.federation_writes_paused = bool(federation_writes_paused)
        self.pilot_owner_subjects = {
            str(subject).strip()
            for subject in pilot_owner_subjects
            if str(subject).strip()
        }
        self.gateway_instance_id = normalize_instance_id(gateway_instance_id)
        self.max_federation_hops = max(1, int(max_federation_hops))
        self.catalog_stale_after_seconds = max(1, int(catalog_stale_after_seconds))
        self.max_result_bytes = max_result_bytes
        self.max_text_bytes = max_text_bytes
        self.max_content_items = max_content_items
        self.max_catalog_tools = max(1, int(max_catalog_tools))
        self.thin_client_transport = thin_client_transport or thin_client_manager
        self.gateway_roots_by_server: dict[str, list[dict[str, str]]] = {}
        for server_id, candidates in (gateway_roots_by_server or {}).items():
            try:
                normalized = [normalize_gateway_root_candidate(item) for item in candidates]
            except McpRootFederationError as exc:
                raise ValueError(f"Invalid Gateway MCP root config for server {server_id}") from exc
            hashes = [item["root_uri_sha256"] for item in normalized]
            if len(set(hashes)) != len(hashes):
                raise ValueError(f"Duplicate Gateway MCP root config for server {server_id}")
            self.gateway_roots_by_server[str(server_id)] = [
                {"uri": item["uri"], "name": item["root_name"]}
                for item in normalized
            ]
        self._active_remote_root_sessions: dict[str, ActiveRemoteRootSession] = {}
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._tenant_semaphores: dict[str, asyncio.Semaphore] = {}
        self._circuits: dict[str, CircuitState] = {}
        self._active_calls: set[asyncio.Task[Any]] = set()
        self._server_rate = SlidingWindowLimiter()
        self._tenant_rate = SlidingWindowLimiter()
        self.telemetry = FederationTelemetry()
        self.credentials = UpstreamCredentialResolver(self)

    async def stop(self) -> None:
        tasks = list(self._active_calls)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._active_remote_root_sessions.clear()

    def configured_gateway_roots(self, server_id: str) -> list[dict[str, str]]:
        return [dict(item) for item in self.gateway_roots_by_server.get(server_id, [])]

    def reconcile_configured_gateway_roots(
        self, db: Session, *, server: McpServer
    ) -> list[Any]:
        try:
            grants = reconcile_gateway_root_candidates(
                db,
                owner_subject=server.owner_subject,
                server=server,
                candidates=self.configured_gateway_roots(server.id),
            )
        except McpRootFederationError as exc:
            raise UpstreamMcpError(exc.code, str(exc), http_status=exc.http_status) from exc
        db.commit()
        return grants

    def _approved_gateway_root_values(
        self, db: Session, *, server: McpServer
    ) -> list[dict[str, str]]:
        return approved_gateway_root_values(
            db,
            owner_subject=server.owner_subject,
            server=server,
            candidates=self.configured_gateway_roots(server.id),
        )

    async def notify_root_grant_change(self, db: Session, *, server: McpServer) -> bool:
        if server.origin == "thin_client":
            runtime = (
                db.query(McpRuntimeConnection)
                .filter(
                    McpRuntimeConnection.owner_subject == server.owner_subject,
                    McpRuntimeConnection.server_id == server.id,
                    McpRuntimeConnection.state == "online",
                )
                .order_by(McpRuntimeConnection.connected_at.desc())
                .first()
            )
            if (
                runtime is None
                or not server.thin_client_id
                or not server.runtime_id
                or not server.local_server_id
            ):
                return False
            grants = approved_root_grants(
                db,
                owner_subject=server.owner_subject,
                server=server,
                runtime=runtime,
            )
            payload = thin_root_sync_payload(server=server, runtime=runtime, grants=grants)
            try:
                return await self.thin_client_transport.send_mcp_control(
                    server.thin_client_id,
                    runtime_id=server.runtime_id,
                    local_server_id=server.local_server_id,
                    connection_instance_id=runtime.connection_instance_id,
                    message=payload,
                    best_effort=True,
                )
            except ThinClientMcpError:
                return False
        roots = self._approved_gateway_root_values(db, server=server)
        digest = _remote_root_set_sha256(roots)
        notified = False
        for state in list(self._active_remote_root_sessions.values()):
            if state.owner_subject != server.owner_subject or state.server_id != server.id:
                continue
            if state.root_set_sha256 == digest:
                continue
            state.policy_generation = server.policy_generation
            state.roots = [dict(item) for item in roots]
            state.root_set_sha256 = digest
            if state.session is not None:
                await state.session.send_roots_list_changed()
                notified = True
        return notified

    def readiness_snapshot(self, db: Session) -> dict[str, Any]:
        servers = db.scalars(select(McpServer)).all()
        status_counts: dict[str, int] = {}
        circuit_counts: dict[str, int] = {}
        stale_catalogs = 0
        now = utcnow()
        for server in servers:
            status_counts[server.status] = status_counts.get(server.status, 0) + 1
            state = self.circuit_state(server.id)
            circuit_counts[state] = circuit_counts.get(state, 0) + 1
            refreshed = server.last_catalog_refreshed_at
            if (
                refreshed is None
                or (now - refreshed).total_seconds() > self.catalog_stale_after_seconds
            ):
                stale_catalogs += 1
        return {
            "enabled": self.federation_enabled,
            "writes_paused": self.federation_writes_paused,
            "pilot_owner_count": len(self.pilot_owner_subjects),
            "active_connections": self.telemetry.active_connections,
            "active_calls": self.telemetry.active_calls,
            "servers": status_counts,
            "circuits": circuit_counts,
            "stale_catalogs": stale_catalogs,
        }

    def prometheus_lines(self, db: Session) -> list[str]:
        snapshot = self.readiness_snapshot(db)
        lines = [
            "# TYPE gateway_mcp_servers gauge",
            "# TYPE gateway_mcp_circuits gauge",
            "# TYPE gateway_mcp_catalogs_stale gauge",
        ]
        for status, value in sorted(snapshot["servers"].items()):
            lines.append(f'gateway_mcp_servers{{status="{status}"}} {value}')
        for state, value in sorted(snapshot["circuits"].items()):
            lines.append(f'gateway_mcp_circuits{{state="{state}"}} {value}')
        lines.append(f"gateway_mcp_catalogs_stale {snapshot['stale_catalogs']}")
        lines.extend(self.telemetry.prometheus_lines())
        return lines

    def circuit_state(self, server_id: str) -> str:
        return self._circuits.get(server_id, CircuitState()).state

    async def validate_endpoint(
        self, endpoint: str, *, purpose: str = "mcp"
    ) -> EndpointResolution:
        try:
            return await resolve_upstream_endpoint(
                endpoint,
                public_base_url=self.public_base_url,
                trusted_internal_origins=self.trusted_internal_origins,
                allow_private_networks=self.allow_private_networks,
                allow_insecure_http=self.allow_insecure_http,
                resolver=resolve_endpoint,
            )
        except FederationBoundaryError as exc:
            raise UpstreamMcpError(
                exc.code,
                exc.message if purpose == "mcp" else f"{purpose}: {exc.message}",
                retryable=exc.code == "MCP_SERVER_OFFLINE",
                http_status=exc.http_status,
            ) from exc

    @staticmethod
    def validate_resource_audience(endpoint: str, audience: str) -> None:
        message = resource_audience_error(endpoint, audience)
        if message is not None:
            raise UpstreamMcpError(
                "MCP_AUTH_REQUIRED",
                message,
                http_status=401,
            )

    async def test_server(
        self, db: Session, *, owner_subject: str, server_id: str
    ) -> dict[str, Any]:
        server = get_server(db, owner_subject=owner_subject, server_id=server_id)
        started = time.monotonic()
        if server.origin == "thin_client":
            if (
                not server.thin_client_id
                or not server.runtime_id
                or not server.local_server_id
            ):
                raise UpstreamMcpError(
                    "MCP_PROTOCOL_MISMATCH",
                    "Thin-client MCP server identity is incomplete",
                    http_status=409,
                )
            try:
                connection = self.thin_client_transport.active_mcp_connection(
                    server.thin_client_id,
                    runtime_id=server.runtime_id,
                    local_server_id=server.local_server_id,
                )
            except ThinClientMcpError as exc:
                self._mark_failure(
                    db,
                    server,
                    UpstreamMcpError(
                        exc.code,
                        exc.message,
                        retryable=exc.retryable,
                        http_status=exc.http_status,
                    ),
                )
                raise UpstreamMcpError(
                    exc.code,
                    exc.message,
                    retryable=exc.retryable,
                    http_status=exc.http_status,
                ) from exc
            runtime = (
                db.query(McpRuntimeConnection)
                .filter(
                    McpRuntimeConnection.owner_subject == owner_subject,
                    McpRuntimeConnection.server_id == server.id,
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
            tool_count = (
                db.query(McpTool)
                .filter(
                    McpTool.owner_subject == owner_subject,
                    McpTool.server_id == server.id,
                    McpTool.lifecycle_state == "active",
                )
                .count()
            )
            server.status = "online"
            server.last_connected_at = utcnow()
            server.updated_at = utcnow()
            db.commit()
            return {
                "server_id": server.id,
                "status": server.status,
                "trust_level": server.trust_level,
                "catalog_generation": server.catalog_generation,
                "negotiated_protocol_version": server.negotiated_protocol_version,
                "last_connected_at": server.last_connected_at,
                "last_catalog_refreshed_at": server.last_catalog_refreshed_at,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "tool_count": tool_count,
                "session_id_present": True,
                "circuit_state": self.circuit_state(server.id),
                "normalized_error_code": None,
            }
        try:
            async with self._bounded(server), self._session(db, server) as (
                session,
                initialized,
                session_id,
            ):
                listed = await session.list_tools()
                tool_count = len(listed.tools)
            self._record_success(server.id)
            self._mark_online(db, server, initialized)
            return {
                "server_id": server.id,
                "status": server.status,
                "trust_level": server.trust_level,
                "catalog_generation": server.catalog_generation,
                "negotiated_protocol_version": server.negotiated_protocol_version,
                "last_connected_at": server.last_connected_at,
                "last_catalog_refreshed_at": server.last_catalog_refreshed_at,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "tool_count": tool_count,
                "session_id_present": session_id is not None,
                "circuit_state": self.circuit_state(server.id),
                "normalized_error_code": None,
            }
        except UpstreamMcpError as exc:
            self._record_failure(server.id, exc)
            self._mark_failure(db, server, exc)
            raise

    async def refresh_server(
        self,
        db: Session,
        *,
        owner_subject: str,
        actor_subject: str,
        server_id: str,
    ) -> McpServer:
        server = get_server(db, owner_subject=owner_subject, server_id=server_id)
        if server.origin == "thin_client":
            if (
                not server.thin_client_id
                or not server.runtime_id
                or not server.local_server_id
            ):
                raise UpstreamMcpError(
                    "MCP_PROTOCOL_MISMATCH",
                    "Thin-client MCP server identity is incomplete",
                    http_status=409,
                )
            try:
                connection = self.thin_client_transport.active_mcp_connection(
                    server.thin_client_id,
                    runtime_id=server.runtime_id,
                    local_server_id=server.local_server_id,
                )
                await self.thin_client_transport.send_mcp_control(
                    server.thin_client_id,
                    runtime_id=server.runtime_id,
                    local_server_id=server.local_server_id,
                    connection_instance_id=connection.connection_instance_id,
                    message={
                        "type": "mcp_refresh_catalog",
                        "reason": "operator_refresh",
                        "expected_catalog_generation": server.catalog_generation,
                    },
                )
            except ThinClientMcpError as exc:
                raise UpstreamMcpError(
                    exc.code,
                    exc.message,
                    retryable=exc.retryable,
                    http_status=exc.http_status,
                ) from exc
            server.status = "discovering"
            server.updated_at = utcnow()
            server.version += 1
            db.commit()
            return server
        generation = server.catalog_generation + 1
        tools_changed = asyncio.Event()
        prompts_changed = asyncio.Event()

        async def handler(message: Any) -> None:
            _record_upstream_catalog_change_notification(
                message,
                tools_changed=tools_changed,
                prompts_changed=prompts_changed,
            )

        try:
            async with self._bounded(server):  # noqa: SIM117
                async with self._session(db, server, message_handler=handler) as (
                    session,
                    initialized,
                    _,
                ):
                    discovered = await _catalog_module.list_session_tools(session)
                    resource_snapshot, resource_template_snapshot = (
                        await _list_session_resource_catalog(session)
                    )
                    prompt_snapshot, prompts_list_changed_seen = (
                        await _list_session_prompt_catalog_stable(
                            session, prompts_changed=prompts_changed
                        )
                    )
            snapshot = _catalog_module.project_session_tool_catalog(discovered)
            try:
                reconciliation = reconcile_catalog_snapshot(
                    db,
                    owner_subject=owner_subject,
                    actor_subject=actor_subject,
                    server_id=server.id,
                    catalog_generation=generation,
                    protocol_version=initialized.protocolVersion,
                    tools=snapshot,
                    max_tools=self.max_catalog_tools,
                    tools_list_changed_seen=tools_changed.is_set(),
                )
                reconcile_resource_catalog(
                    db,
                    owner_subject=owner_subject,
                    server_id=server.id,
                    protocol_version=initialized.protocolVersion,
                    catalog_generation=generation,
                    resources=resource_snapshot,
                    resource_templates=resource_template_snapshot,
                )
                reconcile_prompt_catalog(
                    db,
                    owner_subject=owner_subject,
                    server_id=server.id,
                    protocol_version=initialized.protocolVersion,
                    catalog_generation=generation,
                    prompts=prompt_snapshot,
                )
                if prompts_list_changed_seen:
                    self.telemetry.increment(
                        "catalog_list_changed", capability="prompts", origin="remote"
                    )
            except Exception as exc:
                raise UpstreamMcpError(
                    "MCP_PROTOCOL_MISMATCH",
                    "Upstream MCP catalog snapshot failed validation",
                    http_status=422,
                ) from exc
            server = reconciliation["server"]
            self._record_success(server.id)
            return server
        except UpstreamMcpError as exc:
            self._record_failure(server.id, exc)
            self._mark_failure(db, server, exc)
            raise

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
    ) -> UpstreamCallResult:
        return _invocation_module.replay_existing_invocation(
            self,
            existing,
            actor_subject=actor_subject,
            revision_id=revision_id,
            arguments_sha256=arguments_sha256,
            preparation_id=preparation_id,
            approval_request_id=approval_request_id,
            execution_permit_id=execution_permit_id,
        )

    async def call_exact_revision(
        self,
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
        return await _invocation_module.invoke_exact_revision(
            self,
            db,
            owner_subject=owner_subject,
            actor_subject=actor_subject,
            revision_id=revision_id,
            arguments=arguments,
            timeout_seconds=timeout_seconds,
            idempotency_key=idempotency_key,
            gateway_tool_call_id=gateway_tool_call_id,
            correlation_id=correlation_id,
            preparation_id=preparation_id,
            approval_request_id=approval_request_id,
            execution_permit_id=execution_permit_id,
        )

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
    ) -> types.CallToolResult:
        return await _invocation_module.call_thin_client(
            self,
            db,
            server=server,
            tool_name=tool_name,
            revision_id=revision_id,
            schema_hash=schema_hash,
            catalog_generation=catalog_generation,
            arguments=arguments,
            action_class=action_class,
            timeout_seconds=timeout_seconds,
            idempotency_key=idempotency_key,
            invocation=invocation,
        )

    @staticmethod
    def _assert_exact_capability_binding(
        *,
        owner_subject: str,
        server: McpServer,
        entity: McpCapabilityEntity,
        revision: McpCapabilityEntityRevision,
        allowed_kinds: set[str],
    ) -> None:
        if (
            server.owner_subject != owner_subject
            or entity.owner_subject != owner_subject
            or revision.owner_subject != owner_subject
            or entity.server_id != server.id
            or revision.server_id != server.id
            or revision.entity_id != entity.id
            or entity.current_revision_id != revision.id
            or entity.entity_kind not in allowed_kinds
            or revision.entity_kind != entity.entity_kind
            or entity.lifecycle_state != "active"
        ):
            raise UpstreamMcpError(
                "MCP_CAPABILITY_BINDING_STALE",
                "MCP capability binding is no longer the exact current revision",
                http_status=409,
            )

    @staticmethod
    def _verify_prompt_descriptor_evidence(
        raw_descriptor: dict[str, Any],
        *,
        entity: McpCapabilityEntity,
        revision: McpCapabilityEntityRevision,
    ) -> dict[str, Any]:
        try:
            name_hash, descriptor, argument_schema, content_metadata = (
                normalize_prompt_descriptor(raw_descriptor)
            )
        except McpPromptFederationError as exc:
            raise UpstreamMcpError(
                exc.code,
                exc.message,
                http_status=exc.http_status,
            ) from exc
        schema_hash = sha256_json(
            {
                "entity_kind": "prompt",
                "descriptor": descriptor,
                "argument_schema": argument_schema,
                "content_metadata": content_metadata,
            }
        )
        if name_hash != entity.upstream_key or schema_hash != revision.schema_hash:
            raise UpstreamMcpError(
                "MCP_PROMPT_SCHEMA_CHANGED",
                "MCP prompt descriptor no longer matches the selected exact revision",
                http_status=409,
            )
        return descriptor

    @staticmethod
    def _verify_resource_template_descriptor_evidence(
        raw_descriptor: dict[str, Any],
        *,
        entity: McpCapabilityEntity,
        revision: McpCapabilityEntityRevision,
    ) -> dict[str, Any]:
        try:
            uri_hash, descriptor, argument_schema, content_metadata = (
                normalize_resource_descriptor(
                    raw_descriptor,
                    entity_kind="resource_template",
                )
            )
        except McpResourceFederationError as exc:
            raise UpstreamMcpError(
                exc.code,
                exc.message,
                http_status=exc.http_status,
            ) from exc
        schema_hash = sha256_json(
            {
                "entity_kind": "resource_template",
                "descriptor": descriptor,
                "argument_schema": argument_schema,
                "content_metadata": content_metadata,
            }
        )
        if uri_hash != entity.upstream_key or schema_hash != revision.schema_hash:
            raise UpstreamMcpError(
                "MCP_RESOURCE_SCHEMA_CHANGED",
                "MCP resource template no longer matches the selected exact revision",
                http_status=409,
            )
        return descriptor

    def _exact_thin_client_connection(
        self,
        db: Session,
        *,
        server: McpServer,
    ) -> Any:
        if not server.thin_client_id or not server.runtime_id or not server.local_server_id:
            raise UpstreamMcpError(
                "MCP_PROTOCOL_MISMATCH",
                "Thin-client MCP server identity is incomplete",
                http_status=409,
            )
        try:
            connection = self.thin_client_transport.active_mcp_connection(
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
        return connection

    @staticmethod
    def _thin_client_terminal_result(
        response: dict[str, Any],
        *,
        expected_result_type: str,
        expected_failed_type: str,
        default_code: str,
        default_message: str,
        revision: McpCapabilityEntityRevision,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if response.get("type") == expected_failed_type:
            raise UpstreamMcpError(
                str(response.get("code") or default_code)[:120],
                str(response.get("message") or default_message)[:500],
                retryable=bool(response.get("retryable", False)),
                http_status=int(response.get("http_status", 502)),
            )
        if response.get("type") != expected_result_type:
            raise UpstreamMcpError(
                "MCP_PROTOCOL_MISMATCH",
                "Local MCP runtime returned an invalid capability result",
                http_status=502,
            )
        try:
            generation = int(response.get("catalog_generation", -1))
        except (TypeError, ValueError):
            generation = -1
        if (
            str(response.get("schema_hash") or "") != revision.schema_hash
            or generation != revision.catalog_generation
        ):
            raise UpstreamMcpError(
                "MCP_CAPABILITY_SCHEMA_CHANGED",
                "Local MCP result does not match the selected catalog revision",
                http_status=409,
            )
        descriptor = response.get("descriptor")
        result = response.get("result")
        if not isinstance(descriptor, dict) or not isinstance(result, dict):
            raise UpstreamMcpError(
                "MCP_PROTOCOL_MISMATCH",
                "Local MCP runtime returned malformed capability evidence",
                http_status=502,
            )
        return descriptor, result

    async def get_exact_prompt(
        self,
        db: Session,
        *,
        owner_subject: str,
        server: McpServer,
        entity: McpCapabilityEntity,
        revision: McpCapabilityEntityRevision,
        arguments: dict[str, str],
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        self._assert_exact_capability_binding(
            owner_subject=owner_subject,
            server=server,
            entity=entity,
            revision=revision,
            allowed_kinds={"prompt"},
        )
        try:
            validated_arguments = validate_prompt_arguments(revision, arguments)
            async with self._bounded(server):
                if server.origin == "thin_client":
                    connection = self._exact_thin_client_connection(db, server=server)
                    try:
                        response = await self.thin_client_transport.request_mcp_prompt(
                            server.thin_client_id,
                            runtime_id=server.runtime_id,
                            local_server_id=server.local_server_id,
                            connection_instance_id=connection.connection_instance_id,
                            request_id=str(uuid.uuid4()),
                            server_id=server.id,
                            entity_id=entity.id,
                            revision_id=revision.id,
                            schema_hash=revision.schema_hash,
                            prompt_name_sha256=entity.upstream_key,
                            catalog_generation=revision.catalog_generation,
                            arguments=validated_arguments,
                            timeout_seconds=timeout_seconds or self.call_timeout_seconds,
                        )
                    except ThinClientMcpError as exc:
                        raise UpstreamMcpError(
                            exc.code,
                            exc.message,
                            retryable=exc.retryable,
                            http_status=exc.http_status,
                            unknown_outcome=exc.unknown_outcome,
                        ) from exc
                    raw_descriptor, raw_result = self._thin_client_terminal_result(
                        response,
                        expected_result_type="mcp_prompt_get_result",
                        expected_failed_type="mcp_prompt_get_failed",
                        default_code="MCP_PROMPT_GET_FAILED",
                        default_message="Local MCP prompt retrieval failed",
                        revision=revision,
                    )
                    self._verify_prompt_descriptor_evidence(
                        raw_descriptor,
                        entity=entity,
                        revision=revision,
                    )
                else:
                    async with self._session(db, server) as (session, _handshake, _):
                        raw_descriptor = None
                        for candidate in await _list_session_prompt_catalog(session):
                            try:
                                name_hash, _descriptor, _schema, _metadata = (
                                    normalize_prompt_descriptor(candidate)
                                )
                            except McpPromptFederationError:
                                continue
                            if name_hash == entity.upstream_key:
                                raw_descriptor = candidate
                                break
                        if raw_descriptor is None:
                            raise UpstreamMcpError(
                                "MCP_PROMPT_NOT_FOUND",
                                "The selected MCP prompt is no longer present upstream",
                                http_status=404,
                            )
                        descriptor = self._verify_prompt_descriptor_evidence(
                            raw_descriptor,
                            entity=entity,
                            revision=revision,
                        )
                        upstream_name = str(descriptor.get("upstream_name") or "").strip()
                        if not upstream_name:
                            raise UpstreamMcpError(
                                "MCP_PROTOCOL_MISMATCH",
                                "The selected MCP prompt has no executable upstream name",
                                http_status=502,
                            )
                        try:
                            result = await asyncio.wait_for(
                                session.get_prompt(
                                    upstream_name,
                                    validated_arguments,
                                    allow_input_required=False,
                                ),
                                timeout=timeout_seconds or self.call_timeout_seconds,
                            )
                        except TimeoutError as exc:
                            raise UpstreamMcpError(
                                "MCP_PROMPT_GET_TIMEOUT",
                                "Upstream MCP prompt retrieval exceeded the Gateway deadline",
                                retryable=True,
                                http_status=504,
                            ) from exc
                        if not hasattr(result, "model_dump"):
                            raise UpstreamMcpError(
                                "MCP_PROTOCOL_MISMATCH",
                                "Upstream MCP prompt result is invalid",
                                http_status=502,
                            )
                        raw_result = result.model_dump(
                            mode="json",
                            by_alias=True,
                            exclude_none=True,
                        )
                normalized = normalize_prompt_get_result(
                    raw_result,
                    max_text_bytes=self.max_text_bytes,
                    max_result_bytes=self.max_result_bytes,
                    max_content_items=self.max_content_items,
                )
                self._record_success(server.id)
                return normalized
        except UpstreamMcpError as exc:
            self._record_failure(server.id, exc)
            raise
        except McpPromptFederationError as exc:
            error = UpstreamMcpError(
                exc.code,
                exc.message,
                http_status=exc.http_status,
            )
            self._record_failure(server.id, error)
            raise error from exc
        except (MCPError, OSError, RuntimeError, httpx.HTTPError) as exc:
            error = UpstreamMcpError(
                "MCP_PROMPT_GET_FAILED",
                "Upstream MCP prompt retrieval failed",
                retryable=True,
                http_status=502,
            )
            self._record_failure(server.id, error)
            raise error from exc

    async def complete_exact_reference(
        self,
        db: Session,
        *,
        owner_subject: str,
        server: McpServer,
        entity: McpCapabilityEntity,
        revision: McpCapabilityEntityRevision,
        argument: dict[str, str],
        context_arguments: dict[str, str],
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        self._assert_exact_capability_binding(
            owner_subject=owner_subject,
            server=server,
            entity=entity,
            revision=revision,
            allowed_kinds={"prompt", "resource_template"},
        )
        try:
            validated_argument, validated_context = validate_completion_request(
                revision,
                argument,
                context_arguments,
            )
            async with self._bounded(server):
                if server.origin == "thin_client":
                    connection = self._exact_thin_client_connection(db, server=server)
                    try:
                        response = await self.thin_client_transport.request_mcp_completion(
                            server.thin_client_id,
                            runtime_id=server.runtime_id,
                            local_server_id=server.local_server_id,
                            connection_instance_id=connection.connection_instance_id,
                            request_id=str(uuid.uuid4()),
                            server_id=server.id,
                            entity_id=entity.id,
                            revision_id=revision.id,
                            schema_hash=revision.schema_hash,
                            ref_kind=revision.entity_kind,
                            ref_key_sha256=entity.upstream_key,
                            catalog_generation=revision.catalog_generation,
                            argument=validated_argument,
                            context_arguments=validated_context,
                            timeout_seconds=timeout_seconds or self.call_timeout_seconds,
                        )
                    except ThinClientMcpError as exc:
                        raise UpstreamMcpError(
                            exc.code,
                            exc.message,
                            retryable=exc.retryable,
                            http_status=exc.http_status,
                            unknown_outcome=exc.unknown_outcome,
                        ) from exc
                    raw_descriptor, raw_result = self._thin_client_terminal_result(
                        response,
                        expected_result_type="mcp_completion_result",
                        expected_failed_type="mcp_completion_failed",
                        default_code="MCP_COMPLETION_FAILED",
                        default_message="Local MCP completion failed",
                        revision=revision,
                    )
                    if str(response.get("ref_kind") or revision.entity_kind) != revision.entity_kind:
                        raise UpstreamMcpError(
                            "MCP_PROTOCOL_MISMATCH",
                            "Local MCP completion reference kind changed after selection",
                            http_status=502,
                        )
                    if revision.entity_kind == "prompt":
                        self._verify_prompt_descriptor_evidence(
                            raw_descriptor,
                            entity=entity,
                            revision=revision,
                        )
                    else:
                        self._verify_resource_template_descriptor_evidence(
                            raw_descriptor,
                            entity=entity,
                            revision=revision,
                        )
                else:
                    async with self._session(db, server) as (session, _handshake, _):
                        if revision.entity_kind == "prompt":
                            raw_descriptor = None
                            for candidate in await _list_session_prompt_catalog(session):
                                try:
                                    name_hash, _descriptor, _schema, _metadata = (
                                        normalize_prompt_descriptor(candidate)
                                    )
                                except McpPromptFederationError:
                                    continue
                                if name_hash == entity.upstream_key:
                                    raw_descriptor = candidate
                                    break
                            if raw_descriptor is None:
                                raise UpstreamMcpError(
                                    "MCP_PROMPT_NOT_FOUND",
                                    "The selected MCP prompt is no longer present upstream",
                                    http_status=404,
                                )
                            descriptor = self._verify_prompt_descriptor_evidence(
                                raw_descriptor,
                                entity=entity,
                                revision=revision,
                            )
                            upstream_name = str(descriptor.get("upstream_name") or "").strip()
                            reference: types.PromptReference | types.ResourceTemplateReference = (
                                types.PromptReference(name=upstream_name)
                            )
                        else:
                            _resources, templates = await _list_session_resource_catalog(session)
                            raw_descriptor = None
                            for candidate in templates:
                                try:
                                    uri_hash, _descriptor, _schema, _metadata = (
                                        normalize_resource_descriptor(
                                            candidate,
                                            entity_kind="resource_template",
                                        )
                                    )
                                except McpResourceFederationError:
                                    continue
                                if uri_hash == entity.upstream_key:
                                    raw_descriptor = candidate
                                    break
                            if raw_descriptor is None:
                                raise UpstreamMcpError(
                                    "MCP_RESOURCE_NOT_FOUND",
                                    "The selected MCP resource template is no longer present upstream",
                                    http_status=404,
                                )
                            self._verify_resource_template_descriptor_evidence(
                                raw_descriptor,
                                entity=entity,
                                revision=revision,
                            )
                            upstream_uri = str(raw_descriptor.get("uriTemplate") or "").strip()
                            if not upstream_uri:
                                raise UpstreamMcpError(
                                    "MCP_PROTOCOL_MISMATCH",
                                    "The selected MCP resource template has no executable URI",
                                    http_status=502,
                                )
                            reference = types.ResourceTemplateReference(uri=upstream_uri)
                        try:
                            result = await asyncio.wait_for(
                                session.complete(
                                    reference,
                                    validated_argument,
                                    validated_context,
                                ),
                                timeout=timeout_seconds or self.call_timeout_seconds,
                            )
                        except TimeoutError as exc:
                            raise UpstreamMcpError(
                                "MCP_COMPLETION_TIMEOUT",
                                "Upstream MCP completion exceeded the Gateway deadline",
                                retryable=True,
                                http_status=504,
                            ) from exc
                        if not hasattr(result, "model_dump"):
                            raise UpstreamMcpError(
                                "MCP_PROTOCOL_MISMATCH",
                                "Upstream MCP completion result is invalid",
                                http_status=502,
                            )
                        raw_result = result.model_dump(
                            mode="json",
                            by_alias=True,
                            exclude_none=True,
                        )
                normalized = normalize_completion_result(
                    raw_result,
                    max_result_bytes=self.max_result_bytes,
                )
                self._record_success(server.id)
                return normalized
        except UpstreamMcpError as exc:
            self._record_failure(server.id, exc)
            raise
        except (McpPromptFederationError, McpResourceFederationError) as exc:
            error = UpstreamMcpError(
                exc.code,
                exc.message,
                http_status=exc.http_status,
            )
            self._record_failure(server.id, error)
            raise error from exc
        except (MCPError, OSError, RuntimeError, httpx.HTTPError) as exc:
            error = UpstreamMcpError(
                "MCP_COMPLETION_FAILED",
                "Upstream MCP completion failed",
                retryable=True,
                http_status=502,
            )
            self._record_failure(server.id, error)
            raise error from exc

    async def read_exact_resource(
        self,
        db: Session,
        *,
        owner_subject: str,
        server: McpServer,
        entity: McpCapabilityEntity,
        revision: McpCapabilityEntityRevision,
        arguments: dict[str, str],
        public_uri: str,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        if (
            server.owner_subject != owner_subject
            or entity.owner_subject != owner_subject
            or revision.owner_subject != owner_subject
            or entity.server_id != server.id
            or revision.server_id != server.id
            or revision.entity_id != entity.id
            or entity.current_revision_id != revision.id
        ):
            raise UpstreamMcpError(
                "MCP_RESOURCE_BINDING_STALE",
                "MCP resource binding is no longer the exact current revision",
                http_status=409,
            )
        try:
            async with self._bounded(server):
                if server.origin == "thin_client":
                    raw_descriptor, raw_result, protocol_version = (
                        await self._read_thin_client_resource(
                            db,
                            server=server,
                            entity=entity,
                            revision=revision,
                            arguments=arguments,
                            timeout_seconds=timeout_seconds or self.call_timeout_seconds,
                        )
                    )
                    exact_uri = resolve_live_resource_uri(
                        raw_descriptor=raw_descriptor,
                        revision=revision,
                        arguments=arguments,
                    )
                else:
                    async with self._session(db, server) as (session, handshake, _):
                        resources, templates = await _list_session_resource_catalog(session)
                        candidates = resources if entity.entity_kind == "resource" else templates
                        raw_descriptor = None
                        for candidate in candidates:
                            try:
                                uri_hash, _descriptor, _argument_schema, _content_metadata = (
                                    normalize_resource_descriptor(
                                        candidate, entity_kind=entity.entity_kind
                                    )
                                )
                            except McpResourceFederationError:
                                continue
                            if uri_hash == entity.upstream_key:
                                raw_descriptor = candidate
                                break
                        if raw_descriptor is None:
                            raise UpstreamMcpError(
                                "MCP_RESOURCE_NOT_FOUND",
                                "The selected MCP resource is no longer present upstream",
                                http_status=404,
                            )
                        exact_uri = resolve_live_resource_uri(
                            raw_descriptor=raw_descriptor,
                            revision=revision,
                            arguments=arguments,
                        )
                        try:
                            read_result = await asyncio.wait_for(
                                session.read_resource(exact_uri),
                                timeout=timeout_seconds or self.call_timeout_seconds,
                            )
                        except TimeoutError as exc:
                            raise UpstreamMcpError(
                                "MCP_RESOURCE_READ_TIMEOUT",
                                "Upstream MCP resource read exceeded the Gateway deadline",
                                retryable=True,
                                http_status=504,
                            ) from exc
                        if not hasattr(read_result, "model_dump"):
                            raise UpstreamMcpError(
                                "MCP_PROTOCOL_MISMATCH",
                                "Upstream MCP resource read result is invalid",
                                http_status=502,
                            )
                        raw_result = read_result.model_dump(
                            mode="json", by_alias=True, exclude_none=True
                        )
                        protocol_version = handshake.protocolVersion
                contents = raw_result.get("contents") if isinstance(raw_result, dict) else None
                try:
                    normalized = normalize_resource_read_result(
                        requested_uri=exact_uri,
                        contents=contents,
                        max_result_bytes=self.max_result_bytes,
                    )
                except McpResourceFederationError as exc:
                    raise UpstreamMcpError(
                        exc.code, exc.message, http_status=exc.http_status
                    ) from exc
                public_contents = [dict(item, uri=public_uri) for item in normalized["contents"]]
                content_metadata = dict(normalized["content_metadata"])
                if entity.entity_kind == "resource":
                    content_revision = record_resource_content_revision(
                        db,
                        owner_subject=owner_subject,
                        entity_id=entity.id,
                        protocol_version=protocol_version,
                        catalog_generation=revision.catalog_generation,
                        content_metadata=content_metadata,
                    )
                    provenance = resource_provenance(
                        server=server,
                        entity=entity,
                        catalog_revision=revision,
                        content_revision=content_revision,
                    )
                else:
                    provenance = {
                        "server_id": server.id,
                        "server_origin": server.origin,
                        "entity_id": entity.id,
                        "catalog_revision_id": revision.id,
                        "uri_sha256": content_metadata.get("uri_sha256"),
                        "uri_hint": content_metadata.get("uri_hint"),
                        "content_sha256": content_metadata.get("content_sha256"),
                        "total_bytes": content_metadata.get("total_bytes"),
                        "mime_types": sorted(
                            {
                                str(item.get("mime_type"))
                                for item in content_metadata.get("items", [])
                                if isinstance(item, dict) and item.get("mime_type")
                            }
                        ),
                    }
                self._record_success(server.id)
                return {
                    "contents": public_contents,
                    "_meta": {"gateway": {"resourceProvenance": provenance}},
                }
        except UpstreamMcpError as exc:
            self._record_failure(server.id, exc)
            raise
        except McpResourceFederationError as exc:
            error = UpstreamMcpError(exc.code, exc.message, http_status=exc.http_status)
            self._record_failure(server.id, error)
            raise error from exc
        except (MCPError, OSError, RuntimeError, httpx.HTTPError) as exc:
            error = UpstreamMcpError(
                "MCP_RESOURCE_READ_FAILED",
                "Upstream MCP resource read failed",
                retryable=True,
                http_status=502,
            )
            self._record_failure(server.id, error)
            raise error from exc

    async def _read_thin_client_resource(
        self,
        db: Session,
        *,
        server: McpServer,
        entity: McpCapabilityEntity,
        revision: McpCapabilityEntityRevision,
        arguments: dict[str, str],
        timeout_seconds: float,
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        if not server.thin_client_id or not server.runtime_id or not server.local_server_id:
            raise UpstreamMcpError(
                "MCP_PROTOCOL_MISMATCH",
                "Thin-client MCP server identity is incomplete",
                http_status=409,
            )
        try:
            connection = self.thin_client_transport.active_mcp_connection(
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
                McpRuntimeConnection.connection_instance_id == connection.connection_instance_id,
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
        try:
            response = await self.thin_client_transport.request_mcp_resource(
                server.thin_client_id,
                runtime_id=server.runtime_id,
                local_server_id=server.local_server_id,
                connection_instance_id=connection.connection_instance_id,
                request_id=str(uuid.uuid4()),
                server_id=server.id,
                entity_kind=entity.entity_kind,
                entity_id=entity.id,
                revision_id=revision.id,
                schema_hash=revision.schema_hash,
                uri_sha256=entity.upstream_key,
                catalog_generation=revision.catalog_generation,
                arguments=arguments,
                timeout_seconds=timeout_seconds,
            )
        except ThinClientMcpError as exc:
            raise UpstreamMcpError(
                exc.code,
                exc.message,
                retryable=exc.retryable,
                http_status=exc.http_status,
            ) from exc
        if response.get("type") == "mcp_resource_read_failed":
            raise UpstreamMcpError(
                str(response.get("code") or "MCP_RESOURCE_READ_FAILED")[:120],
                str(response.get("message") or "Local MCP resource read failed")[:500],
                retryable=bool(response.get("retryable", False)),
                http_status=int(response.get("http_status", 502)),
            )
        if response.get("type") != "mcp_resource_read_result":
            raise UpstreamMcpError(
                "MCP_PROTOCOL_MISMATCH",
                "Local MCP runtime returned an invalid resource read result",
                http_status=502,
            )
        if (
            str(response.get("schema_hash") or "") != revision.schema_hash
            or int(response.get("catalog_generation", -1)) != revision.catalog_generation
        ):
            raise UpstreamMcpError(
                "MCP_RESOURCE_SCHEMA_CHANGED",
                "Local MCP resource result does not match the selected catalog revision",
                http_status=409,
            )
        descriptor = response.get("descriptor")
        result = response.get("result")
        if not isinstance(descriptor, dict) or not isinstance(result, dict):
            raise UpstreamMcpError(
                "MCP_PROTOCOL_MISMATCH",
                "Local MCP runtime returned malformed resource evidence",
                http_status=502,
            )
        protocol_version = str(response.get("mcp_protocol_version") or revision.protocol_version)
        return descriptor, result, protocol_version

    async def _find_upstream_tool(self, session: ClientSession, name: str) -> Any:
        return await _catalog_module.find_session_tool(session, name)

    async def _call_with_protocol_timeout(
        self,
        session: ClientSession,
        name: str,
        arguments: dict[str, Any],
        timeout_seconds: float,
        *,
        meta: dict[str, Any] | None = None,
    ) -> types.CallToolResult:
        return await call_with_protocol_timeout(
            self, session, name, arguments, timeout_seconds, meta=meta
        )

    @contextlib.asynccontextmanager
    async def _session(
        self,
        db: Session,
        server: McpServer,
        *,
        message_handler: Callable[[Any], Any] | None = None,
    ) -> AsyncIterator[tuple[ClientSession, UpstreamProtocolHandshake, str | None]]:
        async with open_upstream_session(
            self, db, server, message_handler=message_handler
        ) as connection:
            yield connection

    def federation_enabled_for(self, owner_subject: str) -> bool:
        return self.federation_enabled or owner_subject in self.pilot_owner_subjects

    @contextlib.asynccontextmanager
    async def _bounded(self, server: McpServer) -> AsyncIterator[None]:
        async with bounded_upstream_call(self, server):
            yield

    def _record_success(self, server_id: str) -> None:
        record_upstream_success(self, server_id)

    def _record_failure(self, server_id: str, error: UpstreamMcpError) -> None:
        record_upstream_failure(self, server_id, error)

    @staticmethod
    def _scope_upgrade_error(
        db: Session,
        server: McpServer,
        response: httpx.Response,
    ) -> UpstreamMcpError | None:
        challenged = _bearer_challenge_scopes(response.headers.get("www-authenticate"))
        if not challenged or not server.credential_binding_id:
            return None
        binding = (
            db.query(McpCredentialBinding)
            .filter(
                McpCredentialBinding.id == server.credential_binding_id,
                McpCredentialBinding.owner_subject == server.owner_subject,
                McpCredentialBinding.binding_type == "oauth",
            )
            .one_or_none()
        )
        if binding is None:
            return None
        required = sorted(set(challenged).difference(binding.scopes or []))
        if not required:
            return None
        binding.status = "auth_required"
        binding.updated_at = utcnow()
        server.status = "auth_required"
        server.version += 1
        server.updated_at = utcnow()
        emit_event(
            db,
            event_type="gateway.mcp.oauth.scope_upgrade_required.v1",
            actor_subject=server.owner_subject,
            owner_subject=server.owner_subject,
            action="oauth.scope_upgrade_required",
            resource_type="mcp_credential_binding",
            resource_id=binding.id,
            payload={
                "server_id": server.id,
                "binding_id": binding.id,
                "required_scopes": required,
            },
            commit=False,
        )
        db.commit()
        return UpstreamMcpError(
            "MCP_AUTH_SCOPE_UPGRADE_REQUIRED",
            "Upstream MCP requires additional OAuth scopes",
            http_status=401,
            metadata={
                "required_scopes": required,
                "resource": binding.audience,
            },
        )

    def _mark_online(
        self,
        db: Session,
        server: McpServer,
        initialized: UpstreamProtocolHandshake,
        *,
        commit: bool = True,
    ) -> None:
        server.status = "online"
        server.negotiated_protocol_version = initialized.protocolVersion
        server.capabilities = _model_json(initialized.capabilities)
        instructions = sanitize_server_instructions(initialized.instructions)
        server.sanitized_instructions = instructions
        server.instructions_sha256 = (
            sha256_json({"instructions": instructions}) if instructions else None
        )
        server.last_connected_at = utcnow()
        server.version += 1
        server.updated_at = utcnow()
        if commit:
            db.commit()
            db.refresh(server)

    @staticmethod
    def _mark_failure(db: Session, server: McpServer, error: UpstreamMcpError) -> None:
        if error.code == "MCP_SERVER_DISABLED":
            status = "disabled"
        elif error.code in {
            "MCP_AUTH_REQUIRED",
            "MCP_AUTH_SCOPE_UPGRADE_REQUIRED",
        }:
            status = "auth_required"
        elif error.code == "MCP_SERVER_QUARANTINED":
            status = "quarantined"
        elif error.code in {"MCP_PROTOCOL_MISMATCH", "MCP_TOOL_SCHEMA_CHANGED"}:
            status = "schema_invalid"
        elif error.code == "MCP_SERVER_OFFLINE":
            status = "offline"
        else:
            status = "degraded"
        server.status = status
        server.quarantine_reason = error.code if status == "quarantined" else None
        server.version += 1
        server.updated_at = utcnow()
        db.commit()

    def _limit_result(self, result: types.CallToolResult) -> UpstreamCallResult:
        return _invocation_module.limit_invocation_result(self, result)


def material_to_secret_payload(data: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "mode": data.mode,
        "access_token": _secret_value(data.access_token),
        "refresh_token": _secret_value(data.refresh_token),
        "token_endpoint": str(data.token_endpoint) if data.token_endpoint else None,
        "client_id": data.client_id,
        "client_secret": _secret_value(data.client_secret),
        "expires_at": data.expires_at.isoformat() if data.expires_at else None,
        "header_name": data.header_name,
        "header_value": _secret_value(data.header_value),
    }
    return {key: value for key, value in payload.items() if value is not None}


def build_oauth_authorization_url(
    *,
    authorization_endpoint: str,
    client_id: str,
    redirect_uri: str,
    scopes: list[str],
    state: str,
    code_challenge: str,
    audience: str,
    extra: dict[str, str],
) -> str:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(scopes),
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "resource": audience,
        **extra,
    }
    return f"{authorization_endpoint}?{urlencode(params)}"


def _model_json(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", by_alias=True)
    if isinstance(value, dict):
        return dict(value)
    return {}


def _secret_value(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "get_secret_value"):
        return value.get_secret_value()
    return str(value)
