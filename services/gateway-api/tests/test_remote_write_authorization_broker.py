from __future__ import annotations

import asyncio
import hashlib
import json

import pytest
from fastapi import HTTPException
from gateway_api.thin_client_control import ThinClientConnectionManager


class ActiveFence:
    def __init__(self) -> None:
        self.active = True

    def is_active(self) -> bool:
        return self.active

    def release(self) -> None:
        self.active = False


class RecordingWebSocket:
    def __init__(self) -> None:
        self.sent = asyncio.Event()
        self.payload: dict | None = None

    async def send_json(self, payload: dict) -> None:
        self.payload = payload
        self.sent.set()


def test_v1_capability_and_authorization_are_exact_connection_bound() -> None:
    async def scenario() -> None:
        manager = ThinClientConnectionManager()
        original = await manager.register("client-a", RecordingWebSocket())
        original_socket = original.websocket
        another_client = await manager.register("client-b", RecordingWebSocket())
        other_connection = await manager.register("client-a", RecordingWebSocket())

        assert not manager.register_write_capabilities(
            "client-a",
            original,
            {
                "protocol_version": "1",
                "connection_instance_id": other_connection.connection_instance_id,
                "capabilities": ["remote_write_authorization_v1"],
            },
        )
        assert manager.register_write_capabilities(
            "client-a",
            other_connection,
            {
                "protocol_version": "1",
                "connection_instance_id": other_connection.connection_instance_id,
                "capabilities": ["remote_write_authorization_v1"],
            },
        )
        assert manager.supports_remote_write_authorization("client-a")

        arguments = {
            "path": "target.txt",
            "content": "payload",
            "expected_absent": True,
        }
        context = {"path": "target.txt", "lease_data": {"lease_id": "lease-a"}}
        task = asyncio.create_task(
            manager.request(
                "client-a",
                tool="write_file_v1",
                arguments=arguments,
                authorization_context=context,
                timeout_seconds=5,
            )
        )
        target_socket = other_connection.websocket
        await target_socket.sent.wait()
        message = target_socket.payload
        assert message is not None
        assert message["tool"] == "write_file_v1"
        assert message["connection_instance_id"] == other_connection.connection_instance_id
        digest = hashlib.sha256(
            json.dumps(
                arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
        ).hexdigest()
        request = {
            "type": "remote_write_authorization_request",
            "protocol_version": "1",
            "request_id": message["request_id"],
            "connection_instance_id": other_connection.connection_instance_id,
            "path": "target.txt",
            "arguments_sha256": digest,
        }
        assert manager.consume_write_authorization(
            "client-b", another_client, request
        ) is None
        assert manager.consume_write_authorization(
            "client-a", original, request
        ) is None
        assert manager.consume_write_authorization(
            "client-a", other_connection, {**request, "arguments_sha256": "x" * 64}
        ) is None
        assert manager.consume_write_authorization(
            "client-a", other_connection, {**request, "path": "other.txt"}
        ) is None
        assert manager.consume_write_authorization(
            "client-a", other_connection, request
        ) == context
        assert manager.consume_write_authorization(
            "client-a", other_connection, request
        ) is None
        fence = ActiveFence()
        assert manager.attach_write_fence(
            "client-a", other_connection, message["request_id"], fence
        )
        assert manager.record_write_authorization_decision(
            "client-a", other_connection, message["request_id"], approved=True
        )
        assert await manager.complete(
            "client-a",
            other_connection,
            {
                "type": "tool_result",
                "request_id": message["request_id"],
                "ok": True,
                "result": {"status": "complete"},
            },
        )
        receipt = await task
        assert receipt["result"]["status"] == "complete"
        assert fence.is_active()
        receipt["_gateway_write_fence"].release()
        assert manager.consume_write_authorization(
            "client-a", other_connection, request
        ) is None
        assert original_socket.payload is None

    asyncio.run(scenario())


def test_v1_refuses_client_without_exact_capability() -> None:
    async def scenario() -> None:
        manager = ThinClientConnectionManager()
        await manager.register("client-a", RecordingWebSocket())
        with pytest.raises(HTTPException) as rejected:
            await manager.request(
                "client-a",
                tool="write_file_v1",
                arguments={"path": "target.txt"},
                authorization_context={"path": "target.txt"},
                timeout_seconds=1,
            )
        assert rejected.value.status_code == 409
        assert not manager._pending

    asyncio.run(scenario())


def test_v1_success_cannot_bypass_authorization_checkpoint() -> None:
    async def scenario() -> None:
        manager = ThinClientConnectionManager()
        socket = RecordingWebSocket()
        connection = await manager.register("client-a", socket)
        manager.register_write_capabilities(
            "client-a",
            connection,
            {
                "protocol_version": "1",
                "connection_instance_id": connection.connection_instance_id,
                "capabilities": ["remote_write_authorization_v1"],
            },
        )
        arguments = {"path": "locked.txt", "expected_absent": True, "content": "new"}
        context = {"path": "locked.txt", "lease_data": {"lease_id": "lease-a"}}
        task = asyncio.create_task(
            manager.request(
                "client-a",
                tool="write_file_v1",
                arguments=arguments,
                authorization_context=context,
                timeout_seconds=5,
            )
        )
        await socket.sent.wait()
        assert socket.payload is not None
        request_id = socket.payload["request_id"]
        forged = {
            "type": "tool_result",
            "request_id": request_id,
            "ok": True,
            "result": {"after_sha256": "a" * 64},
        }
        assert await manager.complete("client-a", connection, forged) is False
        assert not task.done()
        digest = hashlib.sha256(
            json.dumps(
                arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
        ).hexdigest()
        assert manager.consume_write_authorization(
            "client-a",
            connection,
            {
                "type": "remote_write_authorization_request",
                "protocol_version": "1",
                "connection_instance_id": connection.connection_instance_id,
                "request_id": request_id,
                "path": "locked.txt",
                "arguments_sha256": digest,
            },
        ) == context
        manager.record_write_authorization_decision(
            "client-a", connection, request_id, approved=False
        )
        assert await manager.complete("client-a", connection, forged) is False
        assert not task.done()
        assert await manager.complete(
            "client-a",
            connection,
            {
                "type": "tool_result",
                "request_id": request_id,
                "ok": False,
                "error": "Authorization rejected",
            },
        ) is True
        assert (await task)["ok"] is False

    asyncio.run(scenario())


def test_v1_timeout_after_grant_returns_unknown_outcome() -> None:
    async def scenario() -> None:
        manager = ThinClientConnectionManager()
        socket = RecordingWebSocket()
        connection = await manager.register("client-a", socket)
        manager.register_write_capabilities(
            "client-a",
            connection,
            {
                "protocol_version": "1",
                "connection_instance_id": connection.connection_instance_id,
                "capabilities": ["remote_write_authorization_v1"],
            },
        )
        args = {"path": "guarded.txt", "content": "change", "expected_absent": True}
        task = asyncio.create_task(
            manager.request(
                "client-a",
                tool="write_file_v1",
                arguments=args,
                authorization_context={"path": "guarded.txt"},
                timeout_seconds=0.2,
            )
        )
        await socket.sent.wait()
        assert socket.payload is not None
        request_id = socket.payload["request_id"]
        digest = hashlib.sha256(
            json.dumps(
                args, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
        ).hexdigest()
        assert manager.consume_write_authorization(
            "client-a",
            connection,
            {
                "type": "remote_write_authorization_request",
                "protocol_version": "1",
                "connection_instance_id": connection.connection_instance_id,
                "request_id": request_id,
                "path": "guarded.txt",
                "arguments_sha256": digest,
            },
        ) == {"path": "guarded.txt"}
        fence = ActiveFence()
        assert manager.attach_write_fence(
            "client-a", connection, request_id, fence
        )
        assert manager.record_write_authorization_decision(
            "client-a", connection, request_id, approved=True
        )
        with pytest.raises(HTTPException) as error:
            await task
        assert error.value.status_code == 409
        assert "unknown" in str(error.value.detail).lower()
        assert request_id not in manager._pending

    asyncio.run(scenario())


def test_v1_durable_prepare_precedes_transport_and_failure_blocks_dispatch() -> None:
    async def scenario() -> None:
        manager = ThinClientConnectionManager()
        socket = RecordingWebSocket()
        connection = await manager.register("client-a", socket)
        assert manager.register_write_capabilities(
            "client-a",
            connection,
            {
                "protocol_version": "1",
                "connection_instance_id": connection.connection_instance_id,
                "capabilities": ["remote_write_authorization_v1"],
            },
        )
        arguments = {"path": "guarded.txt", "content": "new", "expected_absent": True}
        prepared: list[tuple[str, str, str]] = []

        def reject_prepare(request_id: str, connection_id: str, digest: str) -> None:
            prepared.append((request_id, connection_id, digest))
            raise HTTPException(status_code=409, detail="Duplicate remote write")

        with pytest.raises(HTTPException) as error:
            await manager.request(
                "client-a",
                tool="write_file_v1",
                arguments=arguments,
                authorization_context={"path": "guarded.txt"},
                prepare_write_intent=reject_prepare,
                timeout_seconds=2,
            )
        assert error.value.status_code == 409
        assert len(prepared) == 1
        request_id, connection_id, digest = prepared[0]
        assert request_id
        assert connection_id == connection.connection_instance_id
        assert digest == hashlib.sha256(
            json.dumps(arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        assert socket.payload is None
        assert not manager._pending

    asyncio.run(scenario())
