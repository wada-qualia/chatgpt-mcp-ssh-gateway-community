from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping

from . import __version__


def build_parser(
    *,
    default_gateway_url: Callable[[], str],
    handlers: Mapping[str, Callable[[argparse.Namespace], int]],
    websocket_reconnect_seconds: float,
) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gateway-cli")
    parser.add_argument("--version", action="version", version=f"gateway-cli {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    version_parser = subparsers.add_parser("version")
    version_parser.set_defaults(func=handlers["version"])

    update_parser = subparsers.add_parser("update")
    update_parser.add_argument("--check", action="store_true")
    update_parser.add_argument("--force", action="store_true")
    update_parser.add_argument("--skip-browser", action="store_true")
    update_parser.add_argument("--release-base-url")
    update_parser.set_defaults(func=handlers["update"])

    rollback_parser = subparsers.add_parser("rollback")
    rollback_parser.set_defaults(func=handlers["rollback"])

    sandbox_parser = subparsers.add_parser("sandbox-call")
    sandbox_parser.add_argument("tool", choices=["list_files", "read_file", "write_file", "run_command"])
    sandbox_parser.add_argument("--arguments", default="{}")
    sandbox_parser.add_argument("--directory", default=".")
    sandbox_parser.set_defaults(func=handlers["sandbox-call"])

    login_parser = subparsers.add_parser("login")
    login_parser.add_argument("--gateway", default=default_gateway_url())
    login_parser.add_argument("--directory", default=".")
    login_parser.add_argument("--device-code")
    login_parser.add_argument("--user-code")
    login_parser.add_argument("--verification-uri")
    login_parser.add_argument("--interval", type=int, default=3)
    login_parser.add_argument("--serve", action="store_true")
    login_parser.add_argument(
        "--mcp-config",
        help="Client-owned JSON configuration for local/private MCP servers.",
    )
    login_parser.add_argument("--connect-timeout", type=float, default=10.0)
    login_parser.add_argument("--ping-interval", type=float, default=20.0)
    login_parser.add_argument("--ping-timeout", type=float, default=20.0)
    login_parser.add_argument("--reconnect-initial-delay", type=float, default=websocket_reconnect_seconds)
    login_parser.add_argument("--max-reconnect-delay", type=float, default=30.0)
    login_parser.add_argument("--max-reconnect-attempts", type=int)
    login_parser.add_argument("--no-tui", action="store_true")
    login_parser.add_argument("--plain-output", action="store_true")
    login_parser.add_argument("--no-color", action="store_true")
    history_group = login_parser.add_mutually_exclusive_group()
    history_group.add_argument("--history-file", help="Append the complete session activity stream to this JSONL file.")
    history_group.add_argument("--no-history-file", action="store_true", help="Disable persistent JSONL session history.")
    login_parser.add_argument("--no-reconnect-jitter", action="store_true")
    login_parser.add_argument("--debug", action="store_true", help="Print retryable WebSocket tracebacks while serving.")
    login_parser.add_argument("--force-auth", action="store_true", help="Ignore saved session and authorize again.")
    login_parser.add_argument("legacy_comment", nargs="*", help=argparse.SUPPRESS)
    login_parser.set_defaults(func=handlers["login"])

    monitor_parser = subparsers.add_parser("monitor")
    monitor_parser.add_argument("--gateway", default=default_gateway_url())
    monitor_parser.add_argument("--directory", default=".")
    monitor_subparsers = monitor_parser.add_subparsers(dest="monitor_command", required=True)

    monitor_list_parser = monitor_subparsers.add_parser("list")
    monitor_list_parser.add_argument("--status")
    monitor_list_parser.add_argument("--json", action="store_true")
    monitor_list_parser.set_defaults(func=handlers["monitor-list"])

    monitor_tail_parser = monitor_subparsers.add_parser("tail")
    monitor_tail_parser.add_argument("session_id")
    monitor_tail_parser.add_argument("--tail", type=int, default=50)
    monitor_tail_parser.add_argument("--start-line", type=int)
    monitor_tail_parser.add_argument("--limit", type=int, default=200)
    monitor_tail_parser.add_argument("--with-metadata", action="store_true")
    monitor_tail_parser.add_argument("--json", action="store_true")
    monitor_tail_parser.set_defaults(func=handlers["monitor-tail"])

    monitor_kill_parser = monitor_subparsers.add_parser("kill")
    monitor_kill_parser.add_argument("session_id")
    monitor_kill_parser.add_argument("--force", action="store_true")
    monitor_kill_parser.add_argument("--json", action="store_true")
    monitor_kill_parser.set_defaults(func=handlers["monitor-kill"])

    return parser
