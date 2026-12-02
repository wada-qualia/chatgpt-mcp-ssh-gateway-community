from gateway_cli import __main__ as cli


def test_update_and_rollback_parser_contract() -> None:
    parser = cli.build_parser()
    update = parser.parse_args(
        ["update", "--check", "--force", "--skip-browser", "--release-base-url", "https://example.invalid"]
    )
    assert update.func is cli.update_command
    assert update.check is True
    assert update.force is True
    assert update.skip_browser is True
    assert update.release_base_url == "https://example.invalid"

    rollback = parser.parse_args(["rollback"])
    assert rollback.func is cli.rollback_command


def test_sandbox_parser_contract() -> None:
    args = cli.build_parser().parse_args(
        ["sandbox-call", "list_files", "--arguments", '{"path":"."}', "--directory", "/tmp/workspace"]
    )
    assert args.func is cli.sandbox_call
    assert args.tool == "list_files"
    assert args.arguments == '{"path":"."}'
    assert args.directory == "/tmp/workspace"


def test_login_and_monitor_parser_contract(monkeypatch) -> None:
    monkeypatch.setenv("GATEWAY_URL", "https://gateway.example.invalid/")
    parser = cli.build_parser()
    login = parser.parse_args(
        ["login", "--directory", "/tmp/workspace", "--mcp-config", "mcp.json", "--no-tui"]
    )
    assert login.func is cli.login
    assert login.gateway == "https://gateway.example.invalid"
    assert login.mcp_config == "mcp.json"
    assert login.no_tui is True

    monitor = parser.parse_args(
        ["monitor", "tail", "session-123", "--start-line", "4", "--limit", "12", "--with-metadata"]
    )
    assert monitor.func is cli.monitor_tail
    assert monitor.session_id == "session-123"
    assert monitor.start_line == 4
    assert monitor.limit == 12
    assert monitor.with_metadata is True

    monitor_list = parser.parse_args(["monitor", "list", "--status", "running"])
    assert monitor_list.func is cli.monitor_list
    assert monitor_list.status == "running"

    monitor_kill = parser.parse_args(["monitor", "kill", "session-123", "--force"])
    assert monitor_kill.func is cli.monitor_kill
    assert monitor_kill.force is True


def test_main_uses_current_dispatch_handler(monkeypatch) -> None:
    def update_stub(args) -> int:
        assert args.check is True
        return 42

    monkeypatch.setattr(cli, "update_command", update_stub)
    assert cli.main(["update", "--check"]) == 42
