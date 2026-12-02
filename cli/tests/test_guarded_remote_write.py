from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from gateway_cli.file_cas_lock import file_cas_lock
from gateway_cli.sandbox import SandboxError, ThinClientSandbox


@pytest.mark.parametrize("authorization", [False, None])
def test_guarded_write_rejects_missing_authorization_before_mutation(
    tmp_path: Path, authorization: bool | None
) -> None:
    target = tmp_path / "guarded.txt"
    target.write_bytes(b"original")
    original_hash = hashlib.sha256(b"original").hexdigest()
    sandbox = ThinClientSandbox(tmp_path)
    observed = []

    def authorize(path: str, arguments: dict[str, object]) -> bool | None:
        observed.append((path, arguments["expected_sha256"]))
        assert target.read_bytes() == b"original"
        return authorization

    with pytest.raises(SandboxError, match="authorization"):
        sandbox.write_file_authorized(
            "guarded.txt",
            arguments={"content": "modified", "expected_sha256": original_hash},
            authorize=authorize,
        )
    assert observed == [("guarded.txt", original_hash)]
    assert target.read_bytes() == b"original"


def test_guarded_write_holds_file_lock_through_authorization_and_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "guarded.txt"
    original_lock = file_cas_lock
    states = []
    original_write = ThinClientSandbox.write_bytes

    def tracked_lock(root: Path, path: Path):
        return original_lock(root, path)

    def tracked_write(self: ThinClientSandbox, path: Path, data: bytes, *, mode=None) -> None:
        assert states == ["authorized"]
        states.append("mutated")
        original_write(self, path, data, mode=mode)

    monkeypatch.setattr("gateway_cli.sandbox.file_cas_lock", tracked_lock)
    monkeypatch.setattr(ThinClientSandbox, "write_bytes", tracked_write)
    sandbox = ThinClientSandbox(tmp_path)

    def authorize(path: str, arguments: dict[str, object]) -> bool:
        assert path == "guarded.txt"
        states.append("authorized")
        assert not target.exists()
        return True

    result = sandbox.write_file_authorized(
        "guarded.txt",
        arguments={"content": "new", "expected_absent": True},
        authorize=authorize,
    )
    assert states == ["authorized", "mutated"]
    assert result["after_sha256"] == hashlib.sha256(b"new").hexdigest()
    assert target.read_bytes() == b"new"


def test_guarded_write_authorization_error_fails_closed(
    tmp_path: Path,
) -> None:
    target = tmp_path / "locked.txt"
    sandbox = ThinClientSandbox(tmp_path)

    def authorize(_path: str, _arguments: dict[str, object]) -> bool:
        raise TimeoutError("gateway response missing")

    with pytest.raises(SandboxError, match="authorization"):
        sandbox.write_file_authorized(
            "locked.txt", arguments={"content": "secret", "expected_absent": True},
            authorize=authorize,
        )
    assert not target.exists()
