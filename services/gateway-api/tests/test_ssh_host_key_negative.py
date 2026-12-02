from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from gateway_api import config
from gateway_api.adapters import ssh


class _RejectPolicy:
    pass


class _AutoAddPolicy:
    pass


class _FailingSshClient:
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.policy: object | None = None
        self.closed = False
        self.attempts = 0
        self.commands = 0

    def load_system_host_keys(self) -> None:
        return None

    def load_host_keys(self, _filename: str) -> None:
        return None

    def set_missing_host_key_policy(self, policy: object) -> None:
        self.policy = policy

    def connect(self, **_kwargs: object) -> None:
        self.attempts += 1
        raise self.error

    def exec_command(self, *_args: object, **_kwargs: object) -> None:
        self.commands += 1
        raise AssertionError("SSH execution must not occur after rejected connection")

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize(
    ("message", "expected_status"),
    [
        ("Server '[node.example.test]:2222' not found in known_hosts", 409),
        ("Host key for server 'node.example.test' does not match", 409),
        ("Authentication failed", 401),
        ("Connection timed out", 504),
    ],
)
def test_ssh_failed_handshake_closes_client_and_preserves_strict_host_key_policy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    message: str,
    expected_status: int,
) -> None:
    monkeypatch.setenv(
        "GATEWAY_SSH_KNOWN_HOSTS_PATH", str(tmp_path / "ssh" / "known_hosts")
    )
    monkeypatch.setenv("GATEWAY_SSH_KNOWN_HOSTS_POLICY", "reject")
    config.get_settings.cache_clear()
    client = _FailingSshClient(RuntimeError(message))
    fake_paramiko = SimpleNamespace(
        SSHClient=lambda: client,
        RejectPolicy=_RejectPolicy,
        AutoAddPolicy=_AutoAddPolicy,
    )
    monkeypatch.setattr(ssh, "_load_paramiko", lambda: fake_paramiko)
    device = SimpleNamespace(
        host="node.example.test", port=2222, username="operator"
    )
    credentials = ssh.SshCredentials(
        auth_type="password", secret="ephemeral-local-test-secret"
    )
    try:
        with pytest.raises(HTTPException) as raised:
            ssh.verify_ssh_connection(device, credentials, timeout_seconds=2)
        assert raised.value.status_code == expected_status
        assert "ephemeral-local-test-secret" not in str(raised.value.detail)
        assert client.attempts == 1
        assert client.commands == 0
        assert client.closed is True
        assert isinstance(client.policy, _RejectPolicy)
    finally:
        config.get_settings.cache_clear()
