from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import pytest
from gateway_cli.remote_write_authorization import RemoteWriteAuthorizer
from gateway_cli.sandbox import SandboxError, ThinClientSandbox


@pytest.mark.parametrize("approved", [True, False])
def test_v1_authorizes_inside_file_lock_before_mutation(
    tmp_path: Path, approved: bool
) -> None:
    async def scenario() -> None:
        target = tmp_path / "guarded.txt"
        target.write_bytes(b"original")
        before = hashlib.sha256(b"original").hexdigest()
        sent: list[dict] = []
        requested = asyncio.Event()

        async def send_json(message: dict) -> None:
            sent.append(message)
            requested.set()

        authorizer = RemoteWriteAuthorizer(
            send_json, asyncio.get_running_loop(), timeout_seconds=1
        )
        authorizer.set_connection("connection-1")
        sandbox = ThinClientSandbox(tmp_path)
        task = asyncio.create_task(
            asyncio.to_thread(
                sandbox.write_file_authorized,
                "guarded.txt",
                arguments={"content": "changed", "expected_sha256": before},
                authorize=lambda path, args: authorizer.authorize_sync(
                    "request-1", path, args
                ),
            )
        )
        await asyncio.wait_for(requested.wait(), timeout=3)
        assert target.read_bytes() == b"original"
        assert len(sent) == 1
        assert sent[0]["type"] == "remote_write_authorization_request"
        assert sent[0]["request_id"] == "request-1"
        assert not authorizer.receive_result(
            {
                "type": "remote_write_authorization_result",
                "protocol_version": "1",
                "connection_instance_id": "wrong-connection",
                "request_id": "request-1",
                "approved": True,
            }
        )
        assert not task.done()
        assert authorizer.receive_result(
            {
                "type": "remote_write_authorization_result",
                "protocol_version": "1",
                "connection_instance_id": "connection-1",
                "request_id": "request-1",
                "approved": approved,
            }
        )
        assert not authorizer.receive_result(
            {
                "type": "remote_write_authorization_result",
                "protocol_version": "1",
                "connection_instance_id": "connection-1",
                "request_id": "request-1",
                "approved": True,
            }
        )
        if approved:
            result = await asyncio.wait_for(task, timeout=3)
            assert result["after_sha256"] == hashlib.sha256(b"changed").hexdigest()
            assert target.read_bytes() == b"changed"
        else:
            with pytest.raises(SandboxError, match="authorization"):
                await asyncio.wait_for(task, timeout=3)
            assert target.read_bytes() == b"original"
        authorizer.close()

    asyncio.run(scenario())


def test_v1_disconnect_prevents_mutation(tmp_path: Path) -> None:
    async def scenario() -> None:
        requested = asyncio.Event()

        async def send_json(_message: dict) -> None:
            requested.set()

        authorizer = RemoteWriteAuthorizer(
            send_json, asyncio.get_running_loop(), timeout_seconds=1
        )
        authorizer.set_connection("connection-1")
        sandbox = ThinClientSandbox(tmp_path)
        target = tmp_path / "new.txt"
        task = asyncio.create_task(
            asyncio.to_thread(
                sandbox.write_file_authorized,
                "new.txt",
                arguments={"content": "should not exist", "expected_absent": True},
                authorize=lambda path, args: authorizer.authorize_sync(
                    "request-1", path, args
                ),
            )
        )
        await asyncio.wait_for(requested.wait(), timeout=3)
        authorizer.close()
        with pytest.raises(SandboxError, match="authorization"):
            await asyncio.wait_for(task, timeout=3)
        assert not target.exists()

    asyncio.run(scenario())


def test_v1_missing_gateway_response_times_out_without_writing(tmp_path: Path) -> None:
    async def scenario() -> None:
        async def send_json(_message: dict) -> None:
            return None

        authorizer = RemoteWriteAuthorizer(
            send_json, asyncio.get_running_loop(), timeout_seconds=0.1
        )
        authorizer.set_connection("connection-1")
        sandbox = ThinClientSandbox(tmp_path)
        with pytest.raises(SandboxError, match="authorization"):
            await asyncio.to_thread(
                sandbox.write_file_authorized,
                "timed-out.txt",
                arguments={"content": "content", "expected_absent": True},
                authorize=lambda path, args: authorizer.authorize_sync(
                    "request-1", path, args
                ),
            )
        assert not (tmp_path / "timed-out.txt").exists()
        authorizer.close()

    asyncio.run(scenario())
