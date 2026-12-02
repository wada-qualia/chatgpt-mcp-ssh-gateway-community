from __future__ import annotations

import asyncio
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException
from gateway_api.remote_write_lease_fence import BoundedWriteLeaseFence
from gateway_api.thin_client_control import ThinClientConnectionManager
from test_remote_write_authorization_broker import RecordingWebSocket
from test_remote_write_lease_fence import TrackedSession


def test_successful_v1_write_requires_a_live_database_fence_until_ack() -> None:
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
        args = {"path": "target.txt", "content": "hello", "expected_absent": True}
        task = asyncio.create_task(
            manager.request(
                "client-a",
                tool="write_file_v1",
                arguments=args,
                authorization_context={"path": "target.txt"},
                timeout_seconds=2,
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
                "request_id": request_id,
                "connection_instance_id": connection.connection_instance_id,
                "path": "target.txt",
                "arguments_sha256": digest,
            },
        ) == {"path": "target.txt"}

        assert not manager.record_write_authorization_decision(
            "client-a", connection, request_id, approved=True
        )
        assert not await manager.complete(
            "client-a",
            connection,
            {"type": "tool_result", "request_id": request_id, "ok": True},
        )
        session = TrackedSession()
        fence = BoundedWriteLeaseFence()
        with ThreadPoolExecutor(max_workers=1) as executor:
            holding = executor.submit(fence.hold, lambda: session, lambda db: True, 1.0)
            assert fence.ready.wait(1.0)
            assert manager.attach_write_fence(
                "client-a", connection, request_id, fence
            )
            assert manager.record_write_authorization_decision(
                "client-a", connection, request_id, approved=True
            )
            assert not session.exited.is_set()
            assert await manager.complete(
                "client-a",
                connection,
                {
                    "type": "tool_result",
                    "request_id": request_id,
                    "ok": True,
                    "result": {"after_sha256": "a" * 64},
                },
            )
            response = await task
            assert response["ok"] is True
            assert response["_gateway_write_fence"] is fence
            assert not session.exited.is_set()
            fence.release()
            assert holding.result(timeout=2) is True
        assert session.exited.is_set()
        assert not fence.is_active()

    asyncio.run(scenario())


def test_expired_grant_cannot_confirm_success_and_is_unknown_outcome() -> None:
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
        args = {"path": "expired.txt", "content": "new", "expected_absent": True}
        task = asyncio.create_task(
            manager.request(
                "client-a",
                tool="write_file_v1",
                arguments=args,
                authorization_context={"path": "expired.txt"},
                timeout_seconds=0.3,
            )
        )
        await socket.sent.wait()
        assert socket.payload is not None
        request_id = socket.payload["request_id"]
        request = {
            "type": "remote_write_authorization_request",
            "protocol_version": "1",
            "request_id": request_id,
            "connection_instance_id": connection.connection_instance_id,
            "path": "expired.txt",
            "arguments_sha256": hashlib.sha256(
                json.dumps(
                    args, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                ).encode("utf-8")
            ).hexdigest(),
        }
        assert manager.consume_write_authorization(
            "client-a", connection, request
        ) is not None
        fence = BoundedWriteLeaseFence()
        with ThreadPoolExecutor(max_workers=1) as executor:
            holding = executor.submit(
                fence.hold, lambda: TrackedSession(), lambda db: True, 0.05
            )
            assert fence.ready.wait(1.0)
            assert manager.attach_write_fence(
                "client-a", connection, request_id, fence
            )
            assert manager.record_write_authorization_decision(
                "client-a", connection, request_id, approved=True
            )
            assert holding.result(timeout=1.0) is True
            assert fence.expired.is_set()
            assert not await manager.complete(
                "client-a",
                connection,
                {"type": "tool_result", "request_id": request_id, "ok": True},
            )
            try:
                await task
            except HTTPException as exc:
                assert exc.status_code == 409
                assert "unknown" in str(exc.detail).lower()
            else:
                raise AssertionError("Expired grant cannot be a confirmed success")

    asyncio.run(scenario())
