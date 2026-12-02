from __future__ import annotations

import asyncio
import contextlib
import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from gateway_cli.local_mcp import (
    LocalMcpConfigError,
    LocalMcpHost,
    LocalMcpServerConfig,
)


class _Dumpable:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    def model_dump(self, **_kwargs: Any) -> dict[str, Any]:
        return self.payload


class _ResourceSession:
    def __init__(self, descriptor: dict[str, Any]) -> None:
        self.descriptor = descriptor
        self.read_uris: list[str] = []

    async def list_resources(self, params: Any = None) -> Any:
        assert params is None
        return SimpleNamespace(resources=[_Dumpable(self.descriptor)], next_cursor=None)

    async def list_resource_templates(self, params: Any = None) -> Any:
        assert params is None
        return SimpleNamespace(resource_templates=[], next_cursor=None)

    async def read_resource(self, uri: str) -> _Dumpable:
        self.read_uris.append(uri)
        return _Dumpable(
            {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "text/plain",
                        "text": "resource body",
                    }
                ]
            }
        )


def _host(tmp_path: Path) -> LocalMcpHost:
    config = LocalMcpServerConfig.from_dict(
        {
            "id": "loopback-a",
            "display_name": "Loopback MCP",
            "transport": "streamable_http",
            "url": "http://127.0.0.1:9000/mcp",
        }
    )
    host = LocalMcpHost(
        runtime_id="runtime-a",
        servers=[config],
        state_path=tmp_path / "state.json",
    )
    host.connection_instance_id = "connection-a"
    host.states["loopback-a"].catalog_generation = 3
    return host


def _message(uri: str) -> dict[str, Any]:
    return {
        "type": "mcp_resource_read",
        "connection_instance_id": "connection-a",
        "runtime_id": "runtime-a",
        "local_server_id": "loopback-a",
        "request_id": "read-1",
        "server_id": "server-a",
        "entity_kind": "resource",
        "entity_id": "entity-a",
        "revision_id": "revision-a",
        "schema_hash": "a" * 64,
        "uri_sha256": hashlib.sha256(uri.encode("utf-8")).hexdigest(),
        "catalog_generation": 3,
        "arguments": {},
    }


def test_resource_read_uses_only_local_descriptor_uri(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _host(tmp_path)
    local_uri = "file:///private/report.txt"
    descriptor = {
        "uri": local_uri,
        "name": "Private report",
        "mimeType": "text/plain",
    }
    session = _ResourceSession(descriptor)

    @contextlib.asynccontextmanager
    async def fake_session(_config: LocalMcpServerConfig):
        yield session, SimpleNamespace(protocol_version="2025-11-25")

    monkeypatch.setattr(host, "_session", fake_session)
    sent: list[dict[str, Any]] = []

    async def send(payload: dict[str, Any]) -> None:
        sent.append(payload)

    async def exercise() -> None:
        assert await host.handle_gateway_message(_message(local_uri), send)
        task = host._active_calls["read-1"]
        await task

    asyncio.run(exercise())
    assert session.read_uris == [local_uri]
    assert sent[-1]["type"] == "mcp_resource_read_result"
    assert sent[-1]["descriptor"] == descriptor
    assert sent[-1]["schema_hash"] == "a" * 64
    assert sent[-1]["catalog_generation"] == 3
    assert sent[-1]["mcp_protocol_version"] == "2025-11-25"


def test_resource_request_rejects_uri_override_and_expands_local_template(
    tmp_path: Path,
) -> None:
    host = _host(tmp_path)
    message = _message("file:///private/report.txt")
    with pytest.raises(LocalMcpConfigError, match="override"):
        host._validate_gateway_resource({**message, "uri": "https://attacker.invalid/x"})
    with pytest.raises(LocalMcpConfigError, match="override"):
        host._validate_gateway_resource({**message, "url": "https://attacker.invalid/x"})

    expanded = host._expand_resource_descriptor(
        {"uriTemplate": "file:///private/{name}.txt"},
        entity_kind="resource_template",
        arguments={"name": "quarterly report"},
    )
    assert expanded == "file:///private/quarterly%20report.txt"


def test_resource_request_rejects_stale_catalog_before_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _host(tmp_path)
    local_uri = "file:///private/report.txt"
    session = _ResourceSession({"uri": local_uri, "name": "Private report"})

    @contextlib.asynccontextmanager
    async def fake_session(_config: LocalMcpServerConfig):
        yield session, SimpleNamespace(protocol_version="2025-11-25")

    monkeypatch.setattr(host, "_session", fake_session)
    sent: list[dict[str, Any]] = []

    async def send(payload: dict[str, Any]) -> None:
        sent.append(payload)

    message = _message(local_uri)
    message["catalog_generation"] = 2

    async def exercise() -> None:
        assert await host.handle_gateway_message(message, send)
        task = host._active_calls["read-1"]
        await task

    asyncio.run(exercise())
    assert session.read_uris == []
    assert sent[-1]["type"] == "mcp_resource_read_failed"
    assert "catalog changed" in sent[-1]["message"]
