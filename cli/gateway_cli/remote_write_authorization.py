from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from collections.abc import Awaitable, Callable
from typing import Any


class RemoteWriteAuthorizer:
    def __init__(
        self,
        send_json: Callable[[dict[str, Any]], Awaitable[None]],
        loop: asyncio.AbstractEventLoop,
        *,
        timeout_seconds: float = 5.0,
    ) -> None:
        self.send_json = send_json
        self.loop = loop
        self.timeout_seconds = timeout_seconds
        self.connection_instance_id: str | None = None
        self.pending: dict[str, asyncio.Future[bool]] = {}
        self.used_request_ids: set[str] = set()
        self.closed = threading.Event()

    def set_connection(self, connection_instance_id: str) -> None:
        if not connection_instance_id or self.closed.is_set():
            return
        self.connection_instance_id = connection_instance_id

    async def request_authorization(
        self, request_id: str, path: str, arguments: dict[str, Any]
    ) -> bool:
        if (
            not request_id
            or not self.connection_instance_id
            or self.closed.is_set()
            or request_id in self.used_request_ids
        ):
            return False
        self.used_request_ids.add(request_id)
        future: asyncio.Future[bool] = self.loop.create_future()
        self.pending[request_id] = future
        try:
            digest = hashlib.sha256(
                json.dumps(
                    arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                ).encode("utf-8")
            ).hexdigest()
            await self.send_json(
                {
                    "type": "remote_write_authorization_request",
                    "protocol_version": "1",
                    "connection_instance_id": self.connection_instance_id,
                    "request_id": request_id,
                    "path": path,
                    "arguments_sha256": digest,
                }
            )
            approved = await asyncio.wait_for(
                future, timeout=self.timeout_seconds
            )
            return approved is True and not self.closed.is_set()
        except (TimeoutError, OSError, RuntimeError, TypeError, ValueError):
            return False
        finally:
            self.pending.pop(request_id, None)

    def receive_result(self, message: dict[str, Any]) -> bool:
        request_id = str(message.get("request_id", ""))
        future = self.pending.get(request_id)
        if (
            future is None
            or future.done()
            or self.closed.is_set()
            or message.get("type") != "remote_write_authorization_result"
            or message.get("protocol_version") != "1"
            or message.get("connection_instance_id") != self.connection_instance_id
            or not isinstance(message.get("approved"), bool)
        ):
            return False
        future.set_result(message["approved"])
        return True

    def authorize_sync(
        self, request_id: str, path: str, arguments: dict[str, Any]
    ) -> bool:
        if self.closed.is_set():
            return False
        task = asyncio.run_coroutine_threadsafe(
            self.request_authorization(request_id, path, arguments),
            self.loop,
        )
        try:
            approved = task.result(timeout=self.timeout_seconds + 2.0)
            return approved is True and not self.closed.is_set()
        except (TimeoutError, OSError, RuntimeError, ValueError):
            task.cancel()
            return False

    def close(self) -> None:
        self.closed.set()
        for future in self.pending.values():
            if not future.done():
                future.set_result(False)
