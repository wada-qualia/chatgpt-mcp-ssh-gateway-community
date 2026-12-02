import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from gateway_cli import updater


def managed_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "managed"
    root.mkdir()
    previous = root / "releases" / "0.8.1" / "venv" / (
        "Scripts/gateway-cli.exe" if os.name == "nt" else "bin/gateway-cli"
    )
    previous.parent.mkdir(parents=True)
    previous.write_text("ready", encoding="utf-8")
    (root / "current").write_text("0.9.0\n", encoding="utf-8")
    (root / "previous").write_text("0.8.1\n", encoding="utf-8")
    monkeypatch.setenv("GATEWAY_CLIENT_INSTALL_ROOT", str(root))
    monkeypatch.setenv("GATEWAY_CLIENT_BIN_DIR", str(tmp_path / "bin"))
    return root


def pointer_pair(root: Path) -> tuple[str, str]:
    return (
        (root / "current").read_text(encoding="utf-8").strip(),
        (root / "previous").read_text(encoding="utf-8").strip(),
    )


def test_rollback_recovers_interruption_after_first_pointer_swap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = managed_root(tmp_path, monkeypatch)
    actual_write = updater.atomic_write_pointer
    injected = False

    def fail_between_pointer_updates(path: Path, value: str) -> None:
        nonlocal injected
        if path.name == "current" and not injected:
            injected = True
            raise OSError("simulated interruption between pointer updates")
        actual_write(path, value)

    monkeypatch.setattr(updater, "atomic_write_pointer", fail_between_pointer_updates)
    with pytest.raises(OSError, match="simulated interruption"):
        updater.rollback_client()

    assert pointer_pair(root) == ("0.9.0", "0.9.0")
    assert (root / ".rollback-pending.json").is_file()

    monkeypatch.setattr(updater, "atomic_write_pointer", actual_write)
    assert updater.rollback_client() == 0
    assert pointer_pair(root) == ("0.8.1", "0.9.0")
    assert not (root / ".rollback-pending.json").exists()


def test_rollback_completed_transaction_is_not_applied_twice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = managed_root(tmp_path, monkeypatch)
    (root / "current").write_text("0.8.1\n", encoding="utf-8")
    (root / "previous").write_text("0.9.0\n", encoding="utf-8")
    updater.atomic_write_pointer(
        root / ".rollback-pending.json",
        json.dumps({"schema_version": 1, "from": "0.9.0", "to": "0.8.1"}),
    )

    assert updater.rollback_client() == 0
    assert pointer_pair(root) == ("0.8.1", "0.9.0")
    assert not (root / ".rollback-pending.json").exists()


def test_rollback_recovers_pending_intent_before_first_swap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = managed_root(tmp_path, monkeypatch)
    updater.atomic_write_pointer(
        root / ".rollback-pending.json",
        json.dumps({"schema_version": 1, "from": "0.9.0", "to": "0.8.1"}),
    )

    assert updater.rollback_client() == 0
    assert pointer_pair(root) == ("0.8.1", "0.9.0")
    assert not (root / ".rollback-pending.json").exists()


@pytest.mark.parametrize(
    "journal",
    [
        "{bad-json",
        json.dumps({"schema_version": 1, "from": "../outside", "to": "0.8.1"}),
        json.dumps({"schema_version": 99, "from": "0.9.0", "to": "0.8.1"}),
        json.dumps({"schema_version": 1, "from": "0.9.0", "to": "0.9.0"}),
        json.dumps({"schema_version": 1, "from": "0.9.0", "to": "0.7.9"}),
    ],
)
def test_rollback_rejects_invalid_or_foreign_journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, journal: str) -> None:
    root = managed_root(tmp_path, monkeypatch)
    (root / ".rollback-pending.json").write_text(journal, encoding="utf-8")

    with pytest.raises(updater.UpdateError):
        updater.rollback_client()

    assert pointer_pair(root) == ("0.9.0", "0.8.1")
    assert (root / ".rollback-pending.json").exists()


def test_rollback_rejects_traversal_in_previous_version_pointer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = managed_root(tmp_path, monkeypatch)
    (root / "previous").write_text("../../outside\n", encoding="utf-8")

    with pytest.raises(updater.UpdateError):
        updater.rollback_client()

    assert pointer_pair(root) == ("0.9.0", "../../outside")
    assert not (root / ".rollback-pending.json").exists()


def test_rollback_failure_before_journal_creation_leaves_pointer_pair_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = managed_root(tmp_path, monkeypatch)
    actual_write = updater.atomic_write_pointer

    def fail_journal(path: Path, value: str) -> None:
        if path.name == ".rollback-pending.json":
            raise OSError("simulated journal failure")
        actual_write(path, value)

    monkeypatch.setattr(updater, "atomic_write_pointer", fail_journal)
    with pytest.raises(OSError, match="simulated journal failure"):
        updater.rollback_client()

    assert pointer_pair(root) == ("0.9.0", "0.8.1")
    assert not (root / ".rollback-pending.json").exists()


def test_rollback_rejects_concurrent_operation_without_touching_pointers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = managed_root(tmp_path, monkeypatch)

    with updater._rollback_lock(root), pytest.raises(updater.UpdateError, match="in progress"):
        updater.rollback_client()

    assert pointer_pair(root) == ("0.9.0", "0.8.1")
    assert not (root / ".rollback-pending.json").exists()


def test_atomic_pointer_write_removes_owned_temporary_on_replace_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pointer = tmp_path / "current"
    pointer.write_text("old\n", encoding="utf-8")

    def fail_replace(_source: object, _destination: object) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(updater.os, "replace", fail_replace)

    with pytest.raises(OSError, match="simulated replace failure"):
        updater.atomic_write_pointer(pointer, "new")

    assert pointer.read_text(encoding="utf-8") == "old\n"
    assert [item.name for item in tmp_path.iterdir()] == ["current"]


def test_update_refuses_while_a_rollback_journal_is_pending(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = managed_root(tmp_path, monkeypatch)
    updater.atomic_write_pointer(
        root / ".rollback-pending.json",
        json.dumps({"schema_version": 1, "from": "0.9.0", "to": "0.8.1"}),
    )
    operations: list[str] = []

    monkeypatch.setattr(updater, "fetch_verified_release", lambda *_args: {
        "version": "999.0.0",
        "artifacts": {
            "zip": {"url": "https://releases.example.invalid/client.zip", "size": 32, "sha256": "a" * 64},
            "tar_gz": {"url": "https://releases.example.invalid/client.tar.gz", "size": 32, "sha256": "a" * 64},
        },
    })
    monkeypatch.setattr(updater, "compare_versions", lambda *_args: -1)
    monkeypatch.setattr(updater, "download_artifact", lambda *_args: operations.append("download"))

    with pytest.raises(updater.UpdateError, match="pending rollback"):
        updater.update_client()

    assert operations == []
    assert pointer_pair(root) == ("0.9.0", "0.8.1")


def test_update_refuses_while_rollback_lock_is_held(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = managed_root(tmp_path, monkeypatch)
    monkeypatch.setattr(updater, "fetch_verified_release", lambda *_args: {
        "version": "999.0.0",
        "artifacts": {"zip": {}, "tar_gz": {}},
    })
    monkeypatch.setattr(updater, "compare_versions", lambda *_args: -1)

    with updater._rollback_lock(root), pytest.raises(updater.UpdateError, match="in progress"):
        updater.update_client()

    assert pointer_pair(root) == ("0.9.0", "0.8.1")


def test_rollback_recovery_runs_via_real_cli_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = managed_root(tmp_path, monkeypatch)
    updater.atomic_write_pointer(
        root / ".rollback-pending.json",
        json.dumps({"schema_version": 1, "from": "0.9.0", "to": "0.8.1"}),
    )
    (root / "previous").write_text("0.9.0\n", encoding="utf-8")
    env = os.environ.copy()
    source_root = Path(__file__).resolve().parents[2]
    env["PYTHONPATH"] = str(source_root / "cli") + os.pathsep + env.get("PYTHONPATH", "")
    result = subprocess.run(
        [sys.executable, "-m", "gateway_cli", "rollback"],
        env=env,
        check=False,
        text=True,
        capture_output=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert "Recovered interrupted gateway-cli rollback" in result.stdout
    assert pointer_pair(root) == ("0.8.1", "0.9.0")
    assert not (root / ".rollback-pending.json").exists()
