from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Self

import pytest
from gateway_api.remote_write_lease_fence import BoundedWriteLeaseFence


class TrackedSession:
    def __init__(self) -> None:
        self.entered = threading.Event()
        self.exited = threading.Event()

    def __enter__(self) -> Self:
        self.entered.set()
        return self

    def __exit__(self, *_args: object) -> None:
        self.exited.set()


def test_lease_transaction_remains_open_until_write_completion() -> None:
    session = TrackedSession()
    fence = BoundedWriteLeaseFence()
    with ThreadPoolExecutor(max_workers=1) as executor:
        task = executor.submit(fence.hold, lambda: session, lambda db: db is session, 2.0)
        assert fence.ready.wait(1.0)
        assert fence.is_active()
        assert session.entered.is_set()
        assert not session.exited.is_set()
        fence.release()
        assert task.result(timeout=2) is True
    assert session.exited.is_set()
    assert not fence.is_active()


def test_expired_fence_releases_held_transaction_and_refuses_late_success() -> None:
    session = TrackedSession()
    fence = BoundedWriteLeaseFence()
    with ThreadPoolExecutor(max_workers=1) as executor:
        task = executor.submit(fence.hold, lambda: session, lambda db: True, 0.08)
        assert fence.ready.wait(1.0)
        assert fence.is_active()
        assert task.result(timeout=1.0) is True
    assert fence.expired.is_set()
    assert session.exited.is_set()
    assert not fence.is_active()


@pytest.mark.parametrize("rejected", [False, RuntimeError("database unavailable")])
def test_rejected_fence_never_becomes_active(rejected: object) -> None:
    session = TrackedSession()
    fence = BoundedWriteLeaseFence()

    def verify(_db: TrackedSession) -> bool:
        if isinstance(rejected, Exception):
            raise rejected
        return bool(rejected)

    fence.hold(lambda: session, verify, 0.5)
    assert fence.ready.is_set()
    assert not fence.is_active()
    assert session.exited.is_set()
