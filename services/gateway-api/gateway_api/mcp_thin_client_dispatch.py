from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException

from .config import Settings
from .mcp_execution_context import McpExecutionContext
from .models import ThinClient
from .monitoring import monitoring_service
from .thin_client_control import thin_client_manager


@dataclass(frozen=True, slots=True)
class ThinClientToolPorts:
    bounded_timeout: Callable[[Any, Settings], int]
    wrap_result: Callable[..., dict[str, Any]]
    command_result: Callable[..., dict[str, Any]]


async def dispatch_thin_client_tool(
    name: str,
    args: dict[str, Any],
    context: McpExecutionContext,
    ports: ThinClientToolPorts,
) -> dict[str, Any]:
    if not name.startswith("thin_client_") or name == "thin_client_write_file":
        raise ValueError(f"Unsupported thin-client dispatch: {name}")

    user = context.user
    db = context.db
    settings = context.settings
    client = db.get(ThinClient, str(args.get("client_id", "")))
    if client is None or client.owner_subject != user.subject:
        raise HTTPException(status_code=404, detail="Thin client not found")

    tool = name.removeprefix("thin_client_")
    if tool == "list_files":
        arguments = {"path": args.get("path", ".")}
    elif tool == "read_file":
        arguments = {"path": args.get("path", "")}
    elif tool.startswith("browser_"):
        arguments = {key: value for key, value in args.items() if key != "client_id"}
    elif tool == "run_command":
        timeout_seconds = ports.bounded_timeout(args.get("timeout_seconds"), settings)
        session = monitoring_service.create_session(
            db,
            owner_subject=user.subject,
            origin="thin_client",
            resource_id=client.id,
            command=str(args.get("command", "")),
            cwd=str(args.get("cwd", ".")),
            name=str(args.get("session_name") or "") or None,
            settings=settings,
            meta={
                "client_id": client.id,
                "hostname": client.hostname,
                "directory": client.directory,
            },
            chat_context_id=context.chat_context_id,
        )
        arguments = {
            "session_id": session.id,
            "command": args.get("command", ""),
            "cwd": args.get("cwd", "."),
            "timeout_seconds": timeout_seconds,
        }
    else:
        raise HTTPException(status_code=404, detail=f"Unknown thin-client tool: {tool}")

    timeout_seconds = ports.bounded_timeout(args.get("timeout_seconds"), settings)
    if tool == "run_command":
        arguments["timeout_seconds"] = timeout_seconds
    response = await thin_client_manager.request(
        client.id,
        tool="run_monitored_command" if tool == "run_command" else tool,
        arguments=arguments,
        timeout_seconds=10 if tool == "run_command" else timeout_seconds,
    )
    if not response.get("ok"):
        if tool == "run_command":
            monitoring_service.finish_session(
                str(arguments["session_id"]),
                status_value="failed",
                exit_code=None,
                meta={"error": str(response.get("error") or "Thin client tool failed")},
            )
        return ports.wrap_result(
            {
                "client_id": client.id,
                "error": str(response.get("error") or "Thin client tool failed"),
            },
            is_error=True,
        )

    result = response.get("result")
    if not isinstance(result, dict):
        result = {"output": str(result)}
    if tool == "list_files":
        return ports.wrap_result(
            {
                "client_id": client.id,
                "root": str(result.get("root", client.directory)),
                "entries": list(result.get("entries") or []),
            }
        )
    if tool == "read_file":
        return ports.wrap_result(
            {
                "client_id": client.id,
                "path": str(result.get("path", args.get("path", ""))),
                "content": str(result.get("content", "")),
                "truncated": bool(result.get("truncated", False)),
            }
        )
    if tool.startswith("browser_"):
        result_payload = dict(result)
        image_base64 = result_payload.pop("image_base64", None)
        mime_type = str(result_payload.pop("mime_type", "image/png") or "image/png")
        structured = {"client_id": client.id, **result_payload}
        extra_content = []
        if image_base64:
            extra_content.append(
                {"type": "image", "data": str(image_base64), "mimeType": mime_type}
            )
        return ports.wrap_result(structured, extra_content=extra_content)

    run_result = await monitoring_service.wait_for_existing_session(
        db,
        session_id=str(arguments["session_id"]),
        settings=settings,
        background=bool(args.get("background", False)),
    )
    return ports.command_result(
        command=str(args.get("command", "")),
        cwd=str(args.get("cwd", ".")),
        run_result=run_result,
        extra={"client_id": client.id},
    )
