from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from gateway_cli.local_mcp import (
    MCP_THIN_CLIENT_CAPABILITIES,
    LocalMcpConfigError,
    LocalMcpHost,
    LocalMcpServerConfig,
    _root_sync_sha256,
)


def _host(tmp_path: Path) -> tuple[LocalMcpHost, Path]:
    root = tmp_path / "workspace"
    root.mkdir()
    config = LocalMcpServerConfig.from_dict(
        {
            "id": "loopback-a",
            "display_name": "Loopback MCP",
            "transport": "streamable_http",
            "url": "http://127.0.0.1:9000/mcp",
            "roots": [{"path": str(root), "name": "Workspace"}],
        }
    )
    host = LocalMcpHost(
        runtime_id="runtime-a",
        servers=[config],
        state_path=tmp_path / "state.json",
    )
    host.connection_instance_id = "connection-a"
    return host, root.resolve()


def _update(host: LocalMcpHost, *, generation: int = 3, server_id: str = "server-a") -> dict[str, Any]:
    root = host.servers["loopback-a"].roots[0]
    roots = [
        {
            "root_uri_sha256": root.root_uri_sha256,
            "root_name": root.root_name,
            "version": 2,
        }
    ]
    return {
        "type": "mcp_roots_update",
        "connection_instance_id": "connection-a",
        "runtime_id": "runtime-a",
        "local_server_id": "loopback-a",
        "server_id": server_id,
        "policy_generation": generation,
        "root_set_sha256": _root_sync_sha256(
            policy_generation=generation, roots=roots
        ),
        "roots": roots,
    }


def test_root_registration_is_hash_only_and_local_config_is_canonical(tmp_path: Path) -> None:
    host, root = _host(tmp_path)
    registration = host.registration_payload()
    assert "mcp_roots_v1" in MCP_THIN_CLIENT_CAPABILITIES
    descriptor = registration["servers"][0]["roots"][0]
    uri = root.as_uri()
    assert descriptor == {
        "root_uri_sha256": hashlib.sha256(uri.encode()).hexdigest(),
        "root_uri_hint": f"local-root:{hashlib.sha256(uri.encode()).hexdigest()[:12]}",
        "root_name": "Workspace",
    }
    serialized = json.dumps(registration)
    assert str(root) not in serialized
    assert uri not in serialized
    assert "file:" not in serialized


def test_root_config_rejects_traversal_links_and_private_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    traversing = tmp_path / "child" / ".." / "workspace"
    with pytest.raises(LocalMcpConfigError, match="traversal"):
        LocalMcpServerConfig.from_dict(
            {
                "id": "loopback-a",
                "transport": "streamable_http",
                "url": "http://127.0.0.1:9000/mcp",
                "roots": [{"path": str(traversing)}],
            }
        )

    original = Path.is_symlink
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda self: self == root or original(self),
    )
    with pytest.raises(LocalMcpConfigError, match="symlink or junction"):
        LocalMcpServerConfig.from_dict(
            {
                "id": "loopback-a",
                "transport": "streamable_http",
                "url": "http://127.0.0.1:9000/mcp",
                "roots": [{"path": str(root)}],
            }
        )
    monkeypatch.setattr(Path, "is_symlink", original)

    with pytest.raises(LocalMcpConfigError, match="cannot receive"):
        LocalMcpServerConfig.from_dict(
            {
                "id": "private-a",
                "transport": "private_http",
                "url": "http://192.168.1.20:9000/mcp",
                "approved_private_network": True,
                "roots": [{"path": str(root)}],
            }
        )


def test_gateway_update_selects_only_local_hashes_and_returns_file_roots(tmp_path: Path) -> None:
    host, root = _host(tmp_path)
    sent: list[dict[str, Any]] = []

    async def send(payload: dict[str, Any]) -> None:
        sent.append(payload)

    assert asyncio.run(host.handle_gateway_message(_update(host), send))
    assert sent[-1]["type"] == "mcp_roots_update_ack"
    assert sent[-1]["policy_generation"] == 3
    assert "file:" not in json.dumps(sent[-1])
    listed = host._root_list_result("loopback-a")
    assert len(listed.roots) == 1
    assert str(listed.roots[0].uri) == root.as_uri()
    assert listed.roots[0].name == "Workspace"

    event = host._root_notification_events["loopback-a"]
    assert event.is_set()
    event.clear()
    assert asyncio.run(host.handle_gateway_message(_update(host), send))
    assert not event.is_set()

    empty = _update(host)
    empty["roots"] = []
    empty["root_set_sha256"] = _root_sync_sha256(
        policy_generation=3, roots=[]
    )
    assert asyncio.run(host.handle_gateway_message(empty, send))
    assert event.is_set()
    assert host._root_list_result("loopback-a").roots == []


def test_gateway_update_rejects_arbitrary_paths_unknown_roots_and_stale_bindings(
    tmp_path: Path,
) -> None:
    host, _ = _host(tmp_path)
    valid = _update(host, generation=4)
    host._apply_gateway_roots_update(valid)

    injected = _update(host, generation=4)
    injected["path"] = "C:\\attacker"
    with pytest.raises(LocalMcpConfigError, match="override"):
        host._apply_gateway_roots_update(injected)

    unknown = _update(host, generation=4)
    unknown["roots"][0]["root_uri_sha256"] = "f" * 64
    with pytest.raises(LocalMcpConfigError, match="outside the local allowlist"):
        host._apply_gateway_roots_update(unknown)

    stale_runtime = _update(host, generation=4)
    stale_runtime["runtime_id"] = "runtime-b"
    with pytest.raises(LocalMcpConfigError, match="another runtime"):
        host._apply_gateway_roots_update(stale_runtime)

    stale_policy = _update(host, generation=3)
    with pytest.raises(LocalMcpConfigError, match="stale"):
        host._apply_gateway_roots_update(stale_policy)

    other_server = _update(host, generation=4, server_id="server-b")
    with pytest.raises(LocalMcpConfigError, match="another Gateway server"):
        host._apply_gateway_roots_update(other_server)


def test_notification_listener_emits_roots_list_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host, _ = _host(tmp_path)
    entered = asyncio.Event()
    notified = asyncio.Event()

    class Session:
        async def send_roots_list_changed(self) -> None:
            notified.set()

    @contextlib.asynccontextmanager
    async def fake_session(
        _config: LocalMcpServerConfig,
        *,
        message_handler: Any = None,
    ):
        assert message_handler is not None
        entered.set()
        yield Session(), SimpleNamespace(protocol_version="2025-11-25")

    monkeypatch.setattr(host, "_session", fake_session)

    async def send(_payload: dict[str, Any]) -> None:
        return None

    async def exercise() -> None:
        task = asyncio.create_task(host._notification_listener("loopback-a", send))
        await asyncio.wait_for(entered.wait(), timeout=1)
        host._root_notification_events["loopback-a"].set()
        await asyncio.wait_for(notified.wait(), timeout=1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())


def test_roots_required_negotiation_uses_initialize_instead_of_discover(tmp_path: Path) -> None:
    host, _ = _host(tmp_path)
    calls: list[str] = []

    class Session:
        protocol_version = "2026-07-28"

        async def discover(self):
            calls.append("discover")
            return SimpleNamespace(instructions="modern")

        async def initialize(self):
            calls.append("initialize")
            return SimpleNamespace(protocol_version="2025-11-25", instructions="legacy")

    handshake = asyncio.run(host._negotiate_session(Session(), roots_required=True))
    assert calls == ["initialize"]
    assert handshake.protocol_version == "2025-11-25"
    assert handshake.instructions == "legacy"


def test_non_roots_negotiation_keeps_discover_path(tmp_path: Path) -> None:
    host, _ = _host(tmp_path)
    calls: list[str] = []

    class Session:
        protocol_version = "2026-07-28"

        async def discover(self):
            calls.append("discover")
            return SimpleNamespace(instructions="modern")

        async def initialize(self):
            calls.append("initialize")
            return SimpleNamespace(protocol_version="2025-11-25", instructions="legacy")

    handshake = asyncio.run(host._negotiate_session(Session(), roots_required=False))
    assert calls == ["discover"]
    assert handshake.protocol_version == "2026-07-28"
    assert handshake.instructions == "modern"
