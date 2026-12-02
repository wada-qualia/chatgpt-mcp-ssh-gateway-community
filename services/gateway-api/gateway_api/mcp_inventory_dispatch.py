from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from .config import Settings
from .mcp_execution_context import McpExecutionContext
from .models import Device, DockerWorkspace, FileChangeSet, ThinClient, User
from .policy import enforce

INVENTORY_TOOL_NAMES = frozenset(
    {"workspace_info", "list_resources", "file_changes_list", "list_files", "read_file"}
)


@dataclass(frozen=True, slots=True)
class InventoryToolPorts:
    workspace_path: Callable[[User, Settings], Path]
    safe_path: Callable[[User, Settings, str], Path]
    relative_or_dot: Callable[[Path, Path], str]
    ssh_tree: Callable[[list[Device], User, Session], list[dict[str, Any]]]
    ssh_payload: Callable[[Device], dict[str, Any]]
    docker_payload: Callable[[DockerWorkspace], dict[str, Any]]
    thin_payload: Callable[[ThinClient], dict[str, Any]]
    file_change_payload: Callable[[FileChangeSet], dict[str, Any]]


def dispatch_inventory_tool(
    name: str,
    args: dict[str, Any],
    context: McpExecutionContext,
    ports: InventoryToolPorts,
) -> dict[str, Any]:
    if name not in INVENTORY_TOOL_NAMES:
        raise ValueError(f"Unsupported inventory tool: {name}")

    user = context.user
    db = context.db
    settings = context.settings

    if name == "workspace_info":
        path = ports.workspace_path(user, settings)
        return {"workspace": str(path), "user": user.username}

    if name == "list_resources":
        devices = (
            db.query(Device)
            .filter(Device.owner_subject == user.subject, Device.kind == "ssh")
            .order_by(Device.created_at.desc())
            .all()
        )
        workspaces = (
            db.query(DockerWorkspace)
            .filter(DockerWorkspace.owner_subject == user.subject)
            .order_by(DockerWorkspace.created_at.desc())
            .all()
        )
        thin_clients = (
            db.query(ThinClient)
            .filter(ThinClient.owner_subject == user.subject)
            .order_by(ThinClient.created_at.desc())
            .all()
        )
        return {
            "devices": len(devices),
            "docker_workspaces": len(workspaces),
            "thin_clients": len(thin_clients),
            "ssh_device_tree": ports.ssh_tree(devices, user, db),
            "ssh_devices": [ports.ssh_payload(device) for device in devices],
            "docker_workspace_items": [
                ports.docker_payload(workspace) for workspace in workspaces
            ],
            "thin_client_items": [
                ports.thin_payload(client) for client in thin_clients
            ],
        }

    if name == "file_changes_list":
        enforce(user, action="read")
        safe_limit = min(max(int(args.get("limit", 100) or 100), 1), 500)
        query = db.query(FileChangeSet).filter(
            FileChangeSet.owner_subject == user.subject
        )
        if context.chat_context_id is not None:
            query = query.filter(
                FileChangeSet.chat_context_id == context.chat_context_id
            )
        if args.get("origin"):
            query = query.filter(FileChangeSet.origin == str(args["origin"]))
        if args.get("resource_id"):
            query = query.filter(FileChangeSet.resource_id == str(args["resource_id"]))
        return {
            "changes": [
                ports.file_change_payload(change)
                for change in query.order_by(FileChangeSet.created_at.desc())
                .limit(safe_limit)
                .all()
            ]
        }

    root = ports.workspace_path(user, settings)
    target = ports.safe_path(user, settings, str(args.get("path", ".")))
    if name == "list_files":
        if not target.exists():
            raise HTTPException(status_code=404, detail="Path not found")
        entries = []
        for child in sorted(target.iterdir()):
            entries.append(
                {
                    "path": str(child.relative_to(root)),
                    "kind": "dir" if child.is_dir() else "file",
                    "size": child.stat().st_size if child.is_file() else None,
                }
            )
        return {"path": ports.relative_or_dot(root, target), "entries": entries}

    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    data = target.read_bytes()[: settings.max_file_read_bytes]
    return {
        "path": ports.relative_or_dot(root, target),
        "content": data.decode("utf-8", errors="replace"),
        "truncated": target.stat().st_size > len(data),
    }
