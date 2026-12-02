from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from gateway_cli.local_mcp import (
    MCP_THIN_CLIENT_PROTOCOL_VERSION,
    LocalMcpHandshake,
    LocalMcpHost,
    LocalMcpServerConfig,
)
from mcp import types
from mcp.shared.exceptions import MCPError


class _Dumpable:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    def model_dump(self, **_: Any) -> dict[str, Any]:
        return dict(self.payload)


class _PromptSession:
    def __init__(self) -> None:
        self.cursors: list[str | None] = []

    async def list_prompts(self, *, params: Any = None) -> Any:
        cursor = getattr(params, "cursor", None) if params is not None else None
        self.cursors.append(cursor)
        if cursor is None:
            return SimpleNamespace(
                prompts=[_Dumpable({"name": "first"})],
                next_cursor="next",
            )
        return SimpleNamespace(
            prompts=[_Dumpable({"name": "second"})],
            next_cursor=None,
        )


class _LegacyPromptSession:
    async def list_prompts(self, *, params: Any = None) -> Any:
        del params
        raise MCPError(-32601, "Method not found")


def _host(tmp_path: Path) -> LocalMcpHost:
    config = LocalMcpServerConfig.from_dict(
        {
            "id": "loopback-a",
            "display_name": "Loopback MCP",
            "transport": "streamable_http",
            "url": "http://127.0.0.1:9000/mcp",
        }
    )
    return LocalMcpHost(
        runtime_id="runtime-a",
        servers=[config],
        state_path=tmp_path / "state.json",
    )


def test_local_prompt_catalog_paginates_and_legacy_method_not_found_is_empty(
    tmp_path: Path,
) -> None:
    host = _host(tmp_path)
    session = _PromptSession()

    prompts = asyncio.run(host._collect_session_prompt_catalog(session))

    assert [item["name"] for item in prompts] == ["first", "second"]
    assert session.cursors == [None, "next"]
    assert asyncio.run(
        host._collect_session_prompt_catalog(_LegacyPromptSession())
    ) == []


def test_catalog_snapshot_hash_and_generation_include_prompts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _host(tmp_path)
    handshake = LocalMcpHandshake(protocol_version="2025-11-25", instructions="")
    prompt_state = [{"name": "review", "description": "v1"}]

    async def list_tools(_config: LocalMcpServerConfig):
        return handshake, []

    async def list_resources(_config: LocalMcpServerConfig):
        return [], []

    async def list_prompts(_config: LocalMcpServerConfig):
        return [dict(item) for item in prompt_state]

    monkeypatch.setattr(host, "_list_tools", list_tools)
    monkeypatch.setattr(host, "_list_resource_catalog", list_resources)
    monkeypatch.setattr(host, "_list_prompt_catalog", list_prompts)

    first = asyncio.run(host.catalog_snapshot("loopback-a"))
    assert first["prompts"] == prompt_state
    assert first["catalog_generation"] == 1

    prompt_state[0]["description"] = "v2"
    second = asyncio.run(host.catalog_snapshot("loopback-a"))
    assert second["prompts"] == prompt_state
    assert second["catalog_generation"] == 2


def test_real_sdk_prompt_notification_emits_exact_gateway_envelope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        host = _host(tmp_path)
        host.connection_instance_id = "connection-1"
        sent: list[dict[str, Any]] = []
        emitted = asyncio.Event()

        async def send(payload: dict[str, Any]) -> None:
            sent.append(dict(payload))
            emitted.set()

        @contextlib.asynccontextmanager
        async def fake_session(
            _config: LocalMcpServerConfig, *, message_handler: Any = None
        ):
            assert message_handler is not None
            await message_handler(types.PromptListChangedNotification())
            yield None

        monkeypatch.setattr(host, "_session", fake_session)
        task = asyncio.create_task(host._notification_listener("loopback-a", send))
        await asyncio.wait_for(emitted.wait(), timeout=1.0)
        assert sent == [
            {
                "type": "mcp_notification",
                "protocol_version": MCP_THIN_CLIENT_PROTOCOL_VERSION,
                "connection_instance_id": "connection-1",
                "runtime_id": "runtime-a",
                "local_server_id": "loopback-a",
                "method": "notifications/prompts/list_changed",
            }
        ]
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())
