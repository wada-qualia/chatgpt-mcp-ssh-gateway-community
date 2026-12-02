from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from typing import Any

from . import __version__


def print_version(_: argparse.Namespace) -> int:
    print(f"gateway-cli {__version__}")
    return 0


def update_command(
    args: argparse.Namespace,
    *,
    update_client: Callable[..., int],
    update_error_type: type[Exception],
) -> int:
    try:
        return update_client(
            base_url=args.release_base_url,
            check_only=bool(args.check),
            force=bool(args.force),
            skip_browser=bool(args.skip_browser),
        )
    except update_error_type as exc:
        print(f"gateway-cli update: {exc}", file=sys.stderr)
        return 1


def rollback_command(
    _: argparse.Namespace,
    *,
    rollback_client: Callable[[], int],
    update_error_type: type[Exception],
) -> int:
    try:
        return rollback_client()
    except update_error_type as exc:
        print(f"gateway-cli rollback: {exc}", file=sys.stderr)
        return 1


def sandbox_call(
    args: argparse.Namespace,
    *,
    sandbox_factory: Callable[[str], Any],
    sandbox_error_type: type[Exception],
) -> int:
    sandbox = sandbox_factory(args.directory)
    arguments = json.loads(args.arguments) if args.arguments else {}
    try:
        result = sandbox.call(args.tool, arguments)
    except sandbox_error_type as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2), file=sys.stderr)
        return 2
    print(json.dumps({"ok": True, "result": result}, indent=2))
    return 0
