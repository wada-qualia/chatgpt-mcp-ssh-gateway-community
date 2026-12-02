from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException
from gateway_api.thin_client_control import ThinClientConnectionManager


class ReceivingSocket:
    def __init__(self) -> None:
        self.sent = asyncio.Event()
        self.payload: dict | None = None

    async def send_json(self, payload: dict) -> None:
        self.payload = payload
        self.sent.set()


def test_legacy_result_must_match_authenticated_client_and_connection() -> None:
    async def scenario() -> None:
        manager = ThinClientConnectionManager()
        other = await manager.register("client-a", ReceivingSocket())
        foreign = await manager.register("client-b", ReceivingSocket())
        intended_socket = ReceivingSocket()
        intended = await manager.register("client-a", intended_socket)

        request = asyncio.create_task(
            manager.request(
                "client-a", tool="file_state", arguments={"path": "src/a"}, timeout_seconds=3
            )
        )
        await intended_socket.sent.wait()
        assert intended_socket.payload is not None
        request_id = intended_socket.payload["request_id"]
        result = {"type": "tool_result", "request_id": request_id, "ok": True, "result": {"sha256": "approved"}}

        assert await manager.complete("client-b", foreign, result) is False
        assert not request.done()
        assert await manager.complete("client-a", other, result) is False
        assert not request.done()
        assert (
            await manager.complete(
                "client-a", intended, {**result, "type": "mcp_call_result"}
            )
            is False
        )
        assert not request.done()
        assert await manager.complete("client-a", intended, result) is True
        assert (await request)["result"]["sha256"] == "approved"
        assert await manager.complete("client-a", intended, result) is False

    asyncio.run(scenario())


def test_disconnected_connection_cannot_complete_pending_request() -> None:
    async def scenario() -> None:
        manager = ThinClientConnectionManager()
        original_socket = ReceivingSocket()
        original = await manager.register("client-a", original_socket)
        request = asyncio.create_task(
            manager.request(
                "client-a", tool="write_file", arguments={"path": "src/a"}, timeout_seconds=3
            )
        )
        await original_socket.sent.wait()
        assert original_socket.payload is not None
        request_id = original_socket.payload["request_id"]
        await manager.unregister("client-a", original)
        replacement = await manager.register("client-a", ReceivingSocket())

        result = {"type": "tool_result", "request_id": request_id, "ok": True, "result": {}}
        assert await manager.complete("client-a", replacement, result) is False
        assert await manager.complete("client-a", original, result) is False
        with pytest.raises(HTTPException) as rejected:
            await request
        assert rejected.value.status_code == 409

    asyncio.run(scenario())


def test_cancelled_legacy_request_discards_request_id() -> None:
    async def scenario() -> None:
        manager = ThinClientConnectionManager()
        socket = ReceivingSocket()
        connection = await manager.register("client-a", socket)
        task = asyncio.create_task(
            manager.request(
                "client-a",
                tool="write_file",
                arguments={"path": "src/a", "content": "data"},
                timeout_seconds=5,
            )
        )
        await socket.sent.wait()
        assert socket.payload is not None
        request_id = socket.payload["request_id"]

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert request_id not in manager._pending
        assert await manager.complete(
            "client-a",
            connection,
            {
                "type": "tool_result",
                "request_id": request_id,
                "ok": True,
                "result": {},
            },
        ) is False

    asyncio.run(scenario())
