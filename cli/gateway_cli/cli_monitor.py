from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urljoin


def monitor_request(
    args: argparse.Namespace,
    method: str,
    path: str,
    payload: dict | None = None,
    query: dict[str, object | None] | None = None,
    *,
    load_session: Callable[[str, Path], dict],
    send_request: Callable[..., dict | list],
) -> dict | list:
    gateway = args.gateway.rstrip("/")
    directory = Path(args.directory).resolve()
    session = load_session(gateway, directory)
    suffix = ""
    if query:
        filtered = {key: value for key, value in query.items() if value is not None}
        if filtered:
            suffix = f"?{urlencode(filtered)}"
    return send_request(method, urljoin(gateway, path) + suffix, payload=payload, token=str(session["token"]))


def monitor_list(
    args: argparse.Namespace,
    *,
    request: Callable[..., dict | list],
    error_message: Callable[[HTTPError], str],
    print_json: Callable[[object], None],
) -> int:
    try:
        sessions = request(args, "GET", "/api/command-sessions", query={"status": args.status})
    except HTTPError as exc:
        print(f"gateway-cli monitor list: {error_message(exc)}", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(f"gateway-cli monitor list: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print_json(sessions)
        return 0
    if not isinstance(sessions, list) or not sessions:
        print("No command sessions.")
        return 0
    print(f"{'SESSION':36}  {'STATUS':14}  {'ORIGIN':12}  {'LINES':>5}  COMMAND")
    for session in sessions:
        command = str(session.get("command", "")).replace("\n", " ")
        if len(command) > 90:
            command = f"{command[:87]}..."
        print(
            f"{session.get('id', '')!s:36}  "
            f"{session.get('status', '')!s:14}  "
            f"{session.get('origin', '')!s:12}  "
            f"{int(session.get('line_count') or 0):5d}  "
            f"{command}"
        )
    return 0


def monitor_tail(
    args: argparse.Namespace,
    *,
    request: Callable[..., dict | list],
    error_message: Callable[[HTTPError], str],
    print_json: Callable[[object], None],
) -> int:
    query = {
        "start_line": args.start_line,
        "limit": args.limit,
        "tail": args.tail if args.start_line is None else None,
    }
    try:
        output = request(args, "GET", f"/api/command-sessions/{args.session_id}/output", query=query)
    except HTTPError as exc:
        print(f"gateway-cli monitor tail: {error_message(exc)}", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(f"gateway-cli monitor tail: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print_json(output)
        return 0
    if not isinstance(output, dict):
        print(str(output))
        return 0
    for line in output.get("lines") or []:
        if args.with_metadata:
            prefix = f"{int(line.get('line', 0)):>6} {line.get('stream', 'stdout')!s:<6} | "
        else:
            prefix = ""
        print(f"{prefix}{line.get('text', '')}")
    return 0


def monitor_kill(
    args: argparse.Namespace,
    *,
    request: Callable[..., dict | list],
    error_message: Callable[[HTTPError], str],
    print_json: Callable[[object], None],
) -> int:
    try:
        session = request(args, "POST", f"/api/command-sessions/{args.session_id}/terminate", payload={"force": bool(args.force)})
    except HTTPError as exc:
        print(f"gateway-cli monitor kill: {error_message(exc)}", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(f"gateway-cli monitor kill: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print_json(session)
    else:
        status = session.get("status") if isinstance(session, dict) else "unknown"
        print(f"Requested termination for {args.session_id}; status={status}; force={bool(args.force)}")
    return 0
