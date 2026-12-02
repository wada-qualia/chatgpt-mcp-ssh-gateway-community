from __future__ import annotations

import multiprocessing
import os
import tempfile
import threading
from pathlib import Path

import pytest
from gateway_cli.sandbox import SandboxError, ThinClientSandbox


class _ConcurrentSandbox(ThinClientSandbox):
    def __init__(self, root: str, barrier: object) -> None:
        super().__init__(root)
        self.barrier = barrier

    def write_bytes(self, target: Path, raw: bytes, *, mode: object = None) -> None:
        try:
            self.barrier.wait(timeout=1.5)
        except threading.BrokenBarrierError:
            pass
        super().write_bytes(target, raw, mode=mode)


def _write_in_process(
    root: str,
    guard: dict[str, object],
    content: str,
    barrier: object,
    results: object,
    operation: str = "write",
    temp_root: str | None = None,
) -> None:
    if temp_root is not None:
        for name in ("TMPDIR", "TMP", "TEMP"):
            os.environ[name] = temp_root
        tempfile.tempdir = None
    sandbox = _ConcurrentSandbox(root, barrier)
    try:
        outcome = sandbox.write_file(
            "shared.txt",
            arguments={
                "operation": operation,
                "content": content,
                **guard,
            },
        )
        results.put(("accepted", outcome["after_sha256"]))
    except SandboxError as exc:
        results.put(("rejected", str(exc)))


@pytest.mark.parametrize("precondition", ["expected_sha256", "expected_absent"])
def test_two_processes_cannot_both_accept_same_file_cas(
    tmp_path: Path, precondition: str
) -> None:
    import hashlib

    path = tmp_path / "shared.txt"
    if precondition == "expected_sha256":
        path.write_bytes(b"original")
        guard: dict[str, object] = {
            "expected_sha256": hashlib.sha256(b"original").hexdigest()
        }
    else:
        guard = {"expected_absent": True}

    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    results = ctx.Queue()
    processes = [
        ctx.Process(
            target=_write_in_process,
            args=(str(tmp_path), guard, content, barrier, results),
        )
        for content in ("writer-one", "writer-two")
    ]
    for process in processes:
        process.start()
    try:
        for process in processes:
            process.join(timeout=12)
        assert all(process.exitcode == 0 for process in processes)
        outcomes = [results.get(timeout=3) for _ in processes]
        assert sorted(item[0] for item in outcomes) == [
            "accepted",
            "rejected",
        ]
        assert "File precondition failed" in next(
            item[1] for item in outcomes if item[0] == "rejected"
        )
        assert path.read_bytes() in (b"writer-one", b"writer-two")
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=2)
        results.close()
        results.join_thread()


def test_two_processes_append_without_lost_updates(tmp_path: Path) -> None:
    path = tmp_path / "shared.txt"
    path.write_bytes(b"seed")
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    results = ctx.Queue()
    processes = [
        ctx.Process(
            target=_write_in_process,
            args=(str(tmp_path), {}, content, barrier, results, "append"),
        )
        for content in ("writer-one", "writer-two")
    ]
    for process in processes:
        process.start()
    try:
        for process in processes:
            process.join(timeout=12)
        assert all(process.exitcode == 0 for process in processes)
        outcomes = [results.get(timeout=3) for _ in processes]
        assert sorted(item[0] for item in outcomes) == [
            "accepted",
            "accepted",
        ]
        assert path.read_bytes() in (
            b"seedwriter-onewriter-two",
            b"seedwriter-twowriter-one",
        )
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=2)
        results.close()
        results.join_thread()


@pytest.mark.parametrize("value", ["false", "true", 0, 1, [], None])
def test_non_boolean_expected_absent_rejected_before_write(
    tmp_path: Path, value: object
) -> None:
    sandbox = ThinClientSandbox(tmp_path)
    with pytest.raises(SandboxError, match="expected_absent must be a boolean"):
        sandbox.write_file(
            "missing.txt",
            arguments={"content": "bad", "expected_absent": value},
        )
    assert not (tmp_path / "missing.txt").exists()


def test_cas_lock_remains_shared_when_process_temp_directories_differ(
    tmp_path: Path,
) -> None:
    import hashlib

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    path = workspace / "shared.txt"
    path.write_bytes(b"original")
    guard = {"expected_sha256": hashlib.sha256(b"original").hexdigest()}
    temporary = [tmp_path / "temp-first", tmp_path / "temp-second"]
    for directory in temporary:
        directory.mkdir()

    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    results = ctx.Queue()
    processes = [
        ctx.Process(
            target=_write_in_process,
            args=(
                str(workspace),
                guard,
                content,
                barrier,
                results,
                "write",
                str(directory),
            ),
        )
        for content, directory in zip(
            ("writer-one", "writer-two"), temporary, strict=True
        )
    ]
    for process in processes:
        process.start()
    try:
        for process in processes:
            process.join(timeout=12)
        assert all(process.exitcode == 0 for process in processes)
        outcomes = [results.get(timeout=3) for _ in processes]
        assert sorted(item[0] for item in outcomes) == [
            "accepted",
            "rejected",
        ]
        assert path.read_bytes() in (b"writer-one", b"writer-two")
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=2)
        results.close()
        results.join_thread()
