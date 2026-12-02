from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path

import pytest
from gateway_cli import __main__ as cli
from gateway_cli.sandbox import ThinClientSandbox


class ScriptedWebSocket:
    def __init__(self, *, approved: bool, target: Path) -> None:
        self.approved = approved
        self.target = target
        self.incoming: asyncio.Queue[dict | None] = asyncio.Queue()
        self.sent: list[dict] = []
        self.result: dict | None = None
        self.incoming.put_nowait(
            {"type": "mcp_gateway_hello", "connection_instance_id": "connection-a"}
        )

    async def send(self, raw: str) -> None:
        payload = json.loads(raw)
        self.sent.append(payload)
        if payload.get("type") == "thin_client_capabilities":
            self.incoming.put_nowait(
                {
                    "type": "tool_call",
                    "request_id": "write-1",
                    "connection_instance_id": "connection-a",
                    "protocol_version": "1",
                    "tool": "write_file_v1",
                    "arguments": {
                        "path": "target.txt",
                        "content": "changed",
                        "expected_absent": True,
                    },
                }
            )
        elif payload.get("type") == "remote_write_authorization_request":
            assert not self.target.exists()
            assert payload["path"] == "target.txt"
            assert payload["request_id"] == "write-1"
            self.incoming.put_nowait(
                {
                    "type": "remote_write_authorization_result",
                    "protocol_version": "1",
                    "connection_instance_id": "connection-a",
                    "request_id": "write-1",
                    "approved": self.approved,
                }
            )
        elif payload.get("type") == "tool_result":
            self.result = payload
            self.incoming.put_nowait(None)

    def __aiter__(self):
        return self.messages()

    async def messages(self):
        while True:
            message = await self.incoming.get()
            if message is None:
                return
            yield json.dumps(message)


class ScriptedConnection:
    def __init__(self, websocket: ScriptedWebSocket) -> None:
        self.websocket = websocket

    async def __aenter__(self) -> ScriptedWebSocket:
        return self.websocket

    async def __aexit__(self, *_args) -> bool:
        return False


class FakeBrowser:
    def __init__(self, _root: Path) -> None:
        self.closed = False

    async def close_all(self) -> None:
        self.closed = True


@pytest.mark.parametrize("approved", [True, False])
def test_client_websocket_v1_requires_live_authorization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, approved: bool
) -> None:
    target = tmp_path / "target.txt"
    websocket = ScriptedWebSocket(approved=approved, target=target)
    fake_websockets = types.SimpleNamespace(
        connect=lambda *_args, **_kwargs: ScriptedConnection(websocket),
        exceptions=types.SimpleNamespace(),
    )
    monkeypatch.setitem(sys.modules, "websockets", fake_websockets)
    monkeypatch.setattr(cli, "ThinClientBrowserRuntime", FakeBrowser)

    async def scenario() -> None:
        with pytest.raises(EOFError, match="WebSocket connection closed"):
            await asyncio.wait_for(
                cli.serve_ws_once(
                    "http://gateway", "client-a", "test-token", ThinClientSandbox(tmp_path)
                ),
                timeout=8,
            )

    asyncio.run(scenario())
    assert websocket.result is not None
    assert websocket.result["request_id"] == "write-1"
    assert websocket.result["ok"] is approved
    if approved:
        assert target.read_text() == "changed"
    else:
        assert not target.exists()
    assert any(
        entry.get("type") == "thin_client_capabilities" for entry in websocket.sent
    )
    assert any(
        entry.get("type") == "remote_write_authorization_request"
        for entry in websocket.sent
    )
