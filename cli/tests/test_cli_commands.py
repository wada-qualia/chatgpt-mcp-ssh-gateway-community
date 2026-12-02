from __future__ import annotations

import json

from gateway_cli import __main__ as cli
from gateway_cli import cli_commands


def test_version_handler_retains_cli_contract(capsys) -> None:
    assert cli.main(["version"]) == 0
    assert capsys.readouterr().out.startswith("gateway-cli ")
    assert cli.print_version is not cli_commands.print_version


def test_update_handler_retains_flags_and_error_mapping(monkeypatch, capsys) -> None:
    observed = {}

    def fake_update_client(*, base_url, check_only, force, skip_browser):
        observed.update(
            base_url=base_url,
            check_only=check_only,
            force=force,
            skip_browser=skip_browser,
        )
        return 7

    monkeypatch.setattr(cli, "update_client", fake_update_client)
    assert cli.main(
        [
            "update",
            "--check",
            "--force",
            "--skip-browser",
            "--release-base-url",
            "https://releases.example.invalid",
        ]
    ) == 7
    assert observed == {
        "base_url": "https://releases.example.invalid",
        "check_only": True,
        "force": True,
        "skip_browser": True,
    }

    def fail_update(**kwargs):
        raise cli.UpdateError("signature rejected")

    monkeypatch.setattr(cli, "update_client", fail_update)
    assert cli.main(["update", "--check"]) == 1
    assert "gateway-cli update: signature rejected" in capsys.readouterr().err


def test_rollback_retains_existing_function_binding(monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "rollback_client", lambda: 3)
    assert cli.main(["rollback"]) == 3

    def fail_rollback():
        raise cli.UpdateError("no previous release")

    monkeypatch.setattr(cli, "rollback_client", fail_rollback)
    assert cli.main(["rollback"]) == 1
    assert "gateway-cli rollback: no previous release" in capsys.readouterr().err


def test_sandbox_success_and_error_envelopes(monkeypatch, capsys, tmp_path) -> None:
    observed = {}

    class TestSandbox:
        def __init__(self, directory):
            observed["directory"] = directory

        def call(self, tool, arguments):
            observed["tool"] = tool
            observed["arguments"] = arguments
            return {"items": 2}

    monkeypatch.setattr(cli, "ThinClientSandbox", TestSandbox)
    args = [
        "sandbox-call",
        "list_files",
        "--directory",
        str(tmp_path),
        "--arguments",
        '{"path":"."}',
    ]
    assert cli.main(args) == 0
    assert observed == {
        "directory": str(tmp_path),
        "tool": "list_files",
        "arguments": {"path": "."},
    }
    assert json.loads(capsys.readouterr().out) == {
        "ok": True,
        "result": {"items": 2},
    }

    def fail_call(self, tool, arguments):
        raise cli.SandboxError("outside root")

    monkeypatch.setattr(TestSandbox, "call", fail_call)
    assert cli.main(args) == 2
    assert json.loads(capsys.readouterr().err) == {
        "ok": False,
        "error": "outside root",
    }
