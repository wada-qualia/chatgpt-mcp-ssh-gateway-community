from __future__ import annotations

from argparse import Namespace
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError

from gateway_cli import __main__ as cli
from gateway_cli import cli_monitor


def test_monitor_request_filters_query_and_scopes_saved_session(tmp_path: Path) -> None:
    args = Namespace(gateway="https://gateway.example.invalid/", directory=str(tmp_path))
    observed: dict[str, object] = {}

    def load_session(gateway: str, directory: Path) -> dict:
        observed["scope"] = (gateway, directory)
        return {"token": "test-token"}

    def send_request(method: str, url: str, payload=None, token=None):
        observed["request"] = (method, url, payload, token)
        return [{"id": "session-1"}]

    result = cli_monitor.monitor_request(
        args,
        "GET",
        "/api/command-sessions",
        query={"status": "running", "unused": None},
        load_session=load_session,
        send_request=send_request,
    )

    assert result == [{"id": "session-1"}]
    assert observed["scope"] == ("https://gateway.example.invalid", tmp_path.resolve())
    assert observed["request"] == (
        "GET",
        "https://gateway.example.invalid/api/command-sessions?status=running",
        None,
        "test-token",
    )


def test_monitor_list_preserves_injected_handler_and_output(monkeypatch, capsys) -> None:
    calls = []

    def request(args, method, path, payload=None, query=None):
        calls.append((method, path, query))
        return [{"id": "session-1", "status": "running", "origin": "ssh", "line_count": 4, "command": "pwd"}]

    monkeypatch.setattr(cli, "monitor_request", request)
    args = cli.build_parser().parse_args(["monitor", "list", "--status", "running"])

    assert args.func(args) == 0
    assert calls == [("GET", "/api/command-sessions", {"status": "running"})]
    assert "session-1" in capsys.readouterr().out


def test_monitor_tail_preserves_query_and_line_metadata(monkeypatch, capsys) -> None:
    calls = []

    def request(args, method, path, payload=None, query=None):
        calls.append((method, path, query))
        return {"lines": [{"line": 9, "stream": "stdout", "text": "result"}]}

    monkeypatch.setattr(cli, "monitor_request", request)
    args = cli.build_parser().parse_args(
        ["monitor", "tail", "session-1", "--start-line", "9", "--limit", "11", "--with-metadata"]
    )

    assert args.func(args) == 0
    assert calls == [
        (
            "GET",
            "/api/command-sessions/session-1/output",
            {"start_line": 9, "limit": 11, "tail": None},
        )
    ]
    assert "9 stdout | result" in capsys.readouterr().out


def test_monitor_kill_preserves_error_handling(monkeypatch, capsys) -> None:
    def request(args, method, path, payload=None, query=None):
        assert method == "POST"
        assert payload == {"force": True}
        raise HTTPError("https://gateway.example.invalid", 403, "Forbidden", {}, BytesIO(b'{"detail":"denied"}'))

    monkeypatch.setattr(cli, "monitor_request", request)
    args = cli.build_parser().parse_args(["monitor", "kill", "session-1", "--force"])

    assert args.func(args) == 1
    assert "gateway-cli monitor kill: denied" in capsys.readouterr().err
