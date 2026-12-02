from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from .account_settings import effective_ssh_command_profile, raw_ssh_commands_enabled
from .adapters.ssh import load_device_credentials
from .config import Settings
from .events import emit_event
from .mcp_execution_context import McpExecutionContext
from .models import Device, User, utcnow
from .policy import enforce

SSH_TOOL_NAMES = frozenset(
    {
        "ssh_device_info",
        "ssh_device_check_connection",
        "ssh_device_run_action",
        "ssh_device_read_home",
        "ssh_device_run_command",
    }
)


@dataclass(frozen=True, slots=True)
class SshToolPorts:
    visible_device: Callable[[str, User, Session], Device]
    device_payload: Callable[[Device], dict[str, Any]]
    bounded_timeout: Callable[[Any, Settings], int]
    status_from_exception: Callable[[HTTPException], str]
    validate_raw_command: Callable[[str, Settings, str], str]
    action_command: Callable[[str], str]
    verify_connection: Callable[..., str]
    run_monitored: Callable[..., Awaitable[Any]]
    wrap_result: Callable[..., dict[str, Any]]
    command_result: Callable[..., dict[str, Any]]


async def dispatch_ssh_tool(
    name: str,
    args: dict[str, Any],
    context: McpExecutionContext,
    ports: SshToolPorts,
) -> dict[str, Any]:
    if name not in SSH_TOOL_NAMES:
        raise ValueError(f"Unsupported SSH tool: {name}")

    user = context.user
    db = context.db
    settings = context.settings

    if not settings.gateway_ssh_enabled:
        raise HTTPException(status_code=404, detail=f"Unknown tool: {name}")
    device = ports.visible_device(str(args.get("device_id", "")), user, db)

    if name == "ssh_device_info":
        enforce(user, action="read")
        return ports.wrap_result(ports.device_payload(device))

    if name == "ssh_device_check_connection":
        timeout_seconds = ports.bounded_timeout(args.get("timeout_seconds"), settings)
        try:
            credentials = load_device_credentials(device, db)
            status_value = ports.verify_connection(
                device, credentials, timeout_seconds=timeout_seconds
            )
            device.status = status_value
            detail = "authenticated"
        except HTTPException as exc:
            status_value = ports.status_from_exception(exc)
            device.status = status_value
            detail = str(exc.detail)

        device.updated_at = utcnow()
        db.flush()
        db.refresh(device)
        emit_event(
            db,
            event_type="gateway.device.connection_verified.v1",
            actor_subject=user.subject,
            action="verified" if device.status == "verified" else "verification_failed",
            resource_type="device",
            resource_id=device.id,
            payload={
                "device_id": device.id,
                "status": device.status,
                "host": device.host,
                "port": device.port,
            },
            status="success" if device.status == "verified" else "warning",
            commit=False,
        )
        db.commit()
        return ports.wrap_result(
            {"device_id": device.id, "status": device.status, "detail": detail}
        )

    if name == "ssh_device_run_command":
        ssh_command_profile = effective_ssh_command_profile(user, settings)
        if not raw_ssh_commands_enabled(user, settings):
            raise HTTPException(status_code=404, detail=f"Unknown tool: {name}")
        command = ports.validate_raw_command(
            str(args.get("command", "")), settings, ssh_command_profile
        )
        action = "raw_command"
    else:
        action = (
            "home_list"
            if name == "ssh_device_read_home"
            else str(args.get("action", ""))
        )
        if action not in set(settings.ssh_allowed_actions):
            raise HTTPException(status_code=400, detail="Unsupported SSH action")
        command = ports.action_command(action)

    timeout_seconds = ports.bounded_timeout(args.get("timeout_seconds"), settings)
    run_result = await ports.run_monitored(
        db,
        user=user,
        device=device,
        command=command,
        action=action,
        timeout_seconds=timeout_seconds,
        background=bool(args.get("background", False)),
        session_name=str(args.get("session_name") or "") or None,
        settings=settings,
        chat_context_id=context.chat_context_id,
    )
    return ports.command_result(
        command=command,
        cwd="~",
        run_result=run_result,
        extra={"device_id": device.id, "action": action},
    )
