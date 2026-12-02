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
    LocalMcpHandshake,
    LocalMcpHost,
    LocalMcpServerConfig,
)
from mcp import types


class _Dumpable:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    def model_dump(self, **_: Any) -> dict[str, Any]:
        return dict(self.payload)


class _ExecutionSession:
    def __init__(self, descriptor: dict[str, Any]) -> None:
        self.descriptor = descriptor
        self.prompt_calls: list[tuple[str, dict[str, str], bool]] = []
        self.completion_calls: list[tuple[Any, dict[str, str], dict[str, str]]] = []

    async def list_prompts(self, *, params: Any = None) -> Any:
        assert params is None
        return SimpleNamespace(
            prompts=[_Dumpable(self.descriptor)],
            next_cursor=None,
        )

    async def get_prompt(
        self,
        name: str,
        arguments: dict[str, str] | None = None,
        *,
        allow_input_required: bool = False,
        **_: Any,
    ) -> _Dumpable:
        self.prompt_calls.append((name, dict(arguments or {}), allow_input_required))
        return _Dumpable(
            {
                "resultType": "complete",
                "description": "Generated locally",
                "messages": [
                    {"role": "user", "content": {"type": "text", "text": "review"}}
                ],
            }
        )

    async def complete(
        self,
        ref: Any,
        argument: dict[str, str],
        context_arguments: dict[str, str] | None = None,
    ) -> _Dumpable:
        self.completion_calls.append((ref, dict(argument), dict(context_arguments or {})))
        return _Dumpable(
            {
                "resultType": "complete",
                "completion": {"values": ["prod"], "total": 1, "hasMore": False},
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


def _base_message(request_id: str, prompt_name: str) -> dict[str, Any]:
    return {
        "connection_instance_id": "connection-a",
        "runtime_id": "runtime-a",
        "local_server_id": "loopback-a",
        "request_id": request_id,
        "server_id": "server-a",
        "entity_id": "entity-a",
        "revision_id": "revision-a",
        "schema_hash": "a" * 64,
        "catalog_generation": 3,
        "prompt_name_sha256": hashlib.sha256(prompt_name.encode("utf-8")).hexdigest(),
        "arguments": {"environment": "prod"},
    }


def test_prompt_get_uses_only_local_catalog_name_and_rejects_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = _host(tmp_path)
    descriptor = {
        "name": "review.release",
        "description": "Local descriptor",
        "arguments": [{"name": "environment", "required": True}],
    }
    session = _ExecutionSession(descriptor)

    @contextlib.asynccontextmanager
    async def fake_session(_config: LocalMcpServerConfig):
        yield session, LocalMcpHandshake(protocol_version="2025-11-25", instructions="")

    monkeypatch.setattr(host, "_session", fake_session)
    message = {"type": "mcp_prompt_get", **_base_message("prompt-1", "review.release")}
    with pytest.raises(LocalMcpConfigError, match="override"):
        host._validate_gateway_prompt({**message, "prompt_name": "attacker.prompt"})
    sent: list[dict[str, Any]] = []

    async def send(payload: dict[str, Any]) -> None:
        sent.append(payload)

    async def exercise() -> None:
        assert await host.handle_gateway_message(message, send)
        await host._active_calls["prompt-1"]

    asyncio.run(exercise())
    assert session.prompt_calls == [
        ("review.release", {"environment": "prod"}, False)
    ]
    assert sent[-1]["type"] == "mcp_prompt_get_result"
    assert sent[-1]["descriptor"] == descriptor
    assert sent[-1]["mcp_protocol_version"] == "2025-11-25"


def test_prompt_get_stale_generation_fails_before_sdk_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = _host(tmp_path)
    session = _ExecutionSession({"name": "review.release"})

    @contextlib.asynccontextmanager
    async def fake_session(_config: LocalMcpServerConfig):
        yield session, LocalMcpHandshake(protocol_version="2025-11-25", instructions="")

    monkeypatch.setattr(host, "_session", fake_session)
    message = {"type": "mcp_prompt_get", **_base_message("prompt-2", "review.release")}
    message["catalog_generation"] = 2
    sent: list[dict[str, Any]] = []

    async def send(payload: dict[str, Any]) -> None:
        sent.append(payload)

    async def exercise() -> None:
        assert await host.handle_gateway_message(message, send)
        await host._active_calls["prompt-2"]

    asyncio.run(exercise())
    assert session.prompt_calls == []
    assert sent[-1]["type"] == "mcp_prompt_get_failed"
    assert "catalog changed" in sent[-1]["message"]


def test_prompt_completion_builds_reference_from_local_descriptor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = _host(tmp_path)
    session = _ExecutionSession({"name": "review.release"})

    @contextlib.asynccontextmanager
    async def fake_session(_config: LocalMcpServerConfig):
        yield session, LocalMcpHandshake(protocol_version="2025-11-25", instructions="")

    monkeypatch.setattr(host, "_session", fake_session)
    message = {
        "type": "mcp_completion",
        "connection_instance_id": "connection-a",
        "runtime_id": "runtime-a",
        "local_server_id": "loopback-a",
        "request_id": "completion-1",
        "server_id": "server-a",
        "entity_id": "entity-a",
        "revision_id": "revision-a",
        "schema_hash": "a" * 64,
        "catalog_generation": 3,
        "ref_kind": "prompt",
        "ref_key_sha256": hashlib.sha256(b"review.release").hexdigest(),
        "argument": {"name": "environment", "value": "pr"},
        "context_arguments": {"environment": "prod"},
    }
    with pytest.raises(LocalMcpConfigError, match="override"):
        host._validate_gateway_completion({**message, "ref": {"name": "attacker"}})
    sent: list[dict[str, Any]] = []

    async def send(payload: dict[str, Any]) -> None:
        sent.append(payload)

    async def exercise() -> None:
        assert await host.handle_gateway_message(message, send)
        await host._active_calls["completion-1"]

    asyncio.run(exercise())
    assert len(session.completion_calls) == 1
    reference, argument, context_arguments = session.completion_calls[0]
    assert isinstance(reference, types.PromptReference)
    assert reference.name == "review.release"
    assert argument == {"name": "environment", "value": "pr"}
    assert context_arguments == {"environment": "prod"}
    assert sent[-1]["type"] == "mcp_completion_result"
    assert sent[-1]["ref_kind"] == "prompt"
