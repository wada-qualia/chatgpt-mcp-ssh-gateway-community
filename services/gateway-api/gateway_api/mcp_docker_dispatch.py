from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException

from .config import Settings
from .events import emit_event
from .mcp_execution_context import McpExecutionContext
from .models import DockerWorkspace, utcnow
from .monitoring import monitoring_service

DOCKER_TOOL_NAMES = frozenset(
    {
        "docker_workspace_exec",
        "docker_workspace_update",
        "docker_workspace_stop",
        "docker_workspace_start",
        "docker_workspace_delete",
    }
)


@dataclass(frozen=True, slots=True)
class DockerToolPorts:
    adapter_factory: Callable[[Settings], Any]
    safe_container_name: Callable[[str], str]
    wrap_result: Callable[..., dict[str, Any]]
    command_result: Callable[..., dict[str, Any]]


async def dispatch_docker_tool(
    name: str,
    args: dict[str, Any],
    context: McpExecutionContext,
    ports: DockerToolPorts,
) -> dict[str, Any]:
    if name not in DOCKER_TOOL_NAMES:
        raise ValueError(f"Unsupported Docker tool: {name}")

    user = context.user
    db = context.db
    settings = context.settings
    workspace_id = str(args.get("workspace_id", ""))
    workspace = db.get(DockerWorkspace, workspace_id)
    if workspace is None or workspace.owner_subject != user.subject:
        raise HTTPException(status_code=404, detail="Workspace not found")

    if name == "docker_workspace_exec":
        if not settings.gateway_docker_enabled:
            raise HTTPException(status_code=400, detail="Docker execution disabled")
        if not workspace.container_id:
            raise HTTPException(status_code=400, detail="Workspace has no container_id")
        command = str(args.get("command", ""))
        workdir = str(args.get("workdir", "/workspace"))
        run_result = await monitoring_service.run_local_command(
            db,
            owner_subject=user.subject,
            origin="docker",
            resource_id=workspace.id,
            command=command,
            cwd=workdir,
            args=[
                "docker",
                "exec",
                "-w",
                workdir,
                workspace.container_id,
                "sh",
                "-lc",
                command,
            ],
            settings=settings,
            background=bool(args.get("background", False)),
            session_name=str(args.get("session_name") or "") or None,
            meta={"container_id": workspace.container_id, "workspace_id": workspace.id},
            chat_context_id=context.chat_context_id,
        )
        return ports.command_result(
            command=command,
            cwd=workdir,
            run_result=run_result,
            extra={"workspace_id": workspace.id, "workdir": workdir},
        )

    if name == "docker_workspace_update":
        meta = dict(workspace.meta or {})
        detail = meta.get("detail")
        if "name" in args and args.get("name") is not None:
            new_name = str(args.get("name", "")).strip()
            if not new_name:
                raise HTTPException(
                    status_code=400, detail="Workspace name must not be empty"
                )
            if new_name != workspace.name:
                new_container_name = ports.safe_container_name(
                    f"gw-{user.username}-{new_name}-{workspace.id[:8]}"
                )
                if new_container_name != workspace.container_name:
                    detail = ports.adapter_factory(settings).rename_workspace(
                        container_id=workspace.container_id,
                        new_container_name=new_container_name,
                    )
                    workspace.container_name = new_container_name
                workspace.name = new_name
        if "description" in args:
            description = str(args.get("description") or "").strip()
            if description:
                meta["description"] = description
            else:
                meta.pop("description", None)
        if detail:
            meta["detail"] = detail
        workspace.meta = meta
        workspace.updated_at = utcnow()
        db.flush()
        db.refresh(workspace)
        emit_event(
            db,
            event_type="gateway.workspace.changed.v1",
            actor_subject=user.subject,
            action="updated",
            resource_type="docker_workspace",
            resource_id=workspace.id,
            payload={
                "workspace_id": workspace.id,
                "container_id": workspace.container_id,
                "container_name": workspace.container_name,
                "description_set": workspace.description is not None,
            },
            commit=False,
        )
        db.commit()
        return ports.wrap_result(
            {
                "workspace_id": workspace.id,
                "name": workspace.name,
                "description": workspace.description,
                "container_name": workspace.container_name,
            }
        )

    adapter = ports.adapter_factory(settings)
    if name == "docker_workspace_delete":
        container_id = workspace.container_id
        container_name = workspace.container_name
        detail = adapter.remove_workspace(container_id=container_id)
        db.delete(workspace)
        emit_event(
            db,
            event_type="gateway.workspace.changed.v1",
            actor_subject=user.subject,
            action="deleted",
            resource_type="docker_workspace",
            resource_id=workspace_id,
            payload={
                "workspace_id": workspace_id,
                "container_id": container_id,
                "container_name": container_name,
                "detail": detail,
            },
            commit=False,
        )
        db.commit()
        return ports.wrap_result(
            {"workspace_id": workspace_id, "deleted": True, "detail": detail}
        )

    if name == "docker_workspace_stop":
        result = adapter.stop_workspace(container_id=workspace.container_id)
        action = "stopped"
    else:
        result = adapter.start_workspace(container_id=workspace.container_id)
        action = "started"
    workspace.status = result.status
    workspace.meta = {**(workspace.meta or {}), "detail": result.detail}
    workspace.updated_at = utcnow()
    db.flush()
    db.refresh(workspace)
    emit_event(
        db,
        event_type="gateway.workspace.changed.v1",
        actor_subject=user.subject,
        action=action,
        resource_type="docker_workspace",
        resource_id=workspace.id,
        payload={
            "workspace_id": workspace.id,
            "container_id": workspace.container_id,
            "status": workspace.status,
        },
        commit=False,
    )
    db.commit()
    return ports.wrap_result({"workspace_id": workspace.id, "status": workspace.status})
