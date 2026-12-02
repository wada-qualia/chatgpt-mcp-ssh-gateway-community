from __future__ import annotations

import hashlib
import multiprocessing
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from gateway_api import mcp_file_write_dispatch as writes
from gateway_api.agent_coordination import WriteLeaseContext
from gateway_api.mcp_execution_context import McpExecutionContext


def _lease(guard: str, digest: str) -> WriteLeaseContext:
    return WriteLeaseContext(
        room_id="room-1",
        agent_id="agent-1",
        lease_id="lease-1",
        fencing_token=1,
        base_commit="base",
        branch_name="agent/work",
        worktree_path="worktree",
        expected_head="base",
        expected_sha256=digest if guard == "sha" else None,
        expected_absent=guard == "absent",
    )


def _run_write(
    directory: str,
    barrier: object,
    queue: object,
    guard: str,
    digest: str,
    content: str,
) -> None:
    root = Path(directory).resolve()
    target = root / "shared.txt"
    original_write_bytes = Path.write_bytes

    def simultaneous_write(path: Path, raw: bytes) -> int:
        if path == target:
            try:
                barrier.wait(timeout=1.5)
            except threading.BrokenBarrierError:
                pass
        return original_write_bytes(path, raw)

    context = McpExecutionContext(
        user=SimpleNamespace(subject="tenant-a", username="operator"),
        db=SimpleNamespace(),
        settings=SimpleNamespace(
            gateway_agent_allow_unverified_git_context=True,
            max_file_write_bytes=1000,
        ),
        upstream=object(),
        tool_call_id="concurrent-write",
        chat_context_id="ctx-a",
    )
    ports = writes.FileWriteToolPorts(
        workspace_path=lambda _user, _settings: root,
        safe_path=lambda _user, _settings, path: (root / path).resolve(),
        relative_or_dot=lambda base, path: str(path.relative_to(base)),
        local_git_state=lambda *_args: {},
        validate_git_state=lambda *_args: None,
        persist_file_change=lambda *_args, **_kwargs: SimpleNamespace(id="change-a"),
        bounded_timeout=lambda *_args: 3,
        wrap_result=lambda value, **_kwargs: value,
    )
    lease = _lease(guard, digest)
    with (
        patch.object(Path, "write_bytes", simultaneous_write),
        patch.object(
            writes.agent_coordination_service,
            "validate_write_context",
            return_value=lease,
        ),
    ):
        try:
            result = writes.dispatch_server_file_write(
                {"path": "shared.txt", "content": content}, context, ports
            )
            queue.put(("accepted", result["after_sha256"]))
        except HTTPException as exc:
            queue.put(("rejected", exc.status_code, str(exc.detail)))


@pytest.mark.skipif(os.name != "posix", reason="Gateway server runtime requires POSIX")
@pytest.mark.parametrize("guard", ["sha", "absent"])
def test_server_guarded_cas_is_serialized_between_processes(
    tmp_path: Path, guard: str
) -> None:
    target = tmp_path / "shared.txt"
    if guard == "sha":
        target.write_bytes(b"original")
    digest = hashlib.sha256(b"original").hexdigest()
    ctx = multiprocessing.get_context("fork")
    barrier = ctx.Barrier(2)
    queue = ctx.Queue()
    processes = [
        ctx.Process(
            target=_run_write,
            args=(str(tmp_path), barrier, queue, guard, digest, content),
        )
        for content in ("writer-a", "writer-b")
    ]
    for process in processes:
        process.start()
    try:
        for process in processes:
            process.join(timeout=10)
        assert all(process.exitcode == 0 for process in processes)
        outcomes = [queue.get(timeout=3) for _ in processes]
        assert sorted(item[0] for item in outcomes) == ["accepted", "rejected"]
        rejected = next(item for item in outcomes if item[0] == "rejected")
        assert rejected[1] == 409
        assert "File precondition failed" in rejected[2]
        assert target.read_bytes() in (b"writer-a", b"writer-b")
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=2)
        queue.close()
        queue.join_thread()


def _isolated_dispatch_context(root: Path) -> tuple[McpExecutionContext, writes.FileWriteToolPorts]:
    context = McpExecutionContext(
        user=SimpleNamespace(subject="tenant-a", username="operator"),
        db=SimpleNamespace(),
        settings=SimpleNamespace(
            gateway_agent_allow_unverified_git_context=True,
            max_file_write_bytes=1000,
        ),
        upstream=object(),
        tool_call_id="single-write",
        chat_context_id="ctx-a",
    )
    ports = writes.FileWriteToolPorts(
        workspace_path=lambda _user, _settings: root,
        safe_path=lambda _user, _settings, path: (root / path).resolve(),
        relative_or_dot=lambda base, path: str(path.relative_to(base)),
        local_git_state=lambda *_args: {},
        validate_git_state=lambda *_args: None,
        persist_file_change=lambda *_args, **_kwargs: SimpleNamespace(id="change-a"),
        bounded_timeout=lambda *_args: 3,
        wrap_result=lambda value, **_kwargs: value,
    )
    return context, ports


def test_server_revalidates_lease_and_persists_inside_cas_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, ports = _isolated_dispatch_context(tmp_path)
    state = {"inside": False, "validated": False}

    class TrackedLock:
        def __enter__(self) -> None:
            assert not state["inside"]
            state["inside"] = True

        def __exit__(self, *_args: object) -> None:
            assert state["inside"]
            state["inside"] = False

    def validate(*_args: object, **_kwargs: object) -> None:
        assert state["inside"]
        state["validated"] = True

    def persist(*_args: object, **_kwargs: object) -> SimpleNamespace:
        assert state["inside"]
        assert state["validated"]
        assert (tmp_path / "inside.txt").read_text() == "written"
        return SimpleNamespace(id="change-a")

    monkeypatch.setattr(writes, "file_cas_lock", lambda *_args: TrackedLock())
    monkeypatch.setattr(
        writes.agent_coordination_service,
        "validate_write_context",
        validate,
    )
    ports = writes.FileWriteToolPorts(
        workspace_path=ports.workspace_path,
        safe_path=ports.safe_path,
        relative_or_dot=ports.relative_or_dot,
        local_git_state=ports.local_git_state,
        validate_git_state=ports.validate_git_state,
        persist_file_change=persist,
        bounded_timeout=ports.bounded_timeout,
        wrap_result=ports.wrap_result,
    )
    result = writes.dispatch_server_file_write(
        {"path": "inside.txt", "content": "written"}, context, ports
    )
    assert state == {"inside": False, "validated": True}
    assert result["after_sha256"] == hashlib.sha256(b"written").hexdigest()


def test_server_refuses_write_if_cas_lock_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, ports = _isolated_dispatch_context(tmp_path)
    calls = []

    class FailingLock:
        def __enter__(self) -> None:
            raise writes.FileCasLockError("File CAS lock is unavailable")

        def __exit__(self, *_args: object) -> None:
            raise AssertionError("Failed lock was never acquired")

    monkeypatch.setattr(writes, "file_cas_lock", lambda *_args: FailingLock())
    monkeypatch.setattr(
        writes.agent_coordination_service,
        "validate_write_context",
        lambda *_args, **_kwargs: calls.append("validated"),
    )
    with pytest.raises(HTTPException) as rejected:
        writes.dispatch_server_file_write(
            {"path": "blocked.txt", "content": "untrusted"}, context, ports
        )
    assert rejected.value.status_code == 503
    assert calls == []
    assert not (tmp_path / "blocked.txt").exists()
