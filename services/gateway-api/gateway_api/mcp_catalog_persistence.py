from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from .models import McpServer, McpTool, McpToolRevision, utcnow


def persist_catalog_snapshot(
    db: Session,
    *,
    owner_subject: str,
    actor_subject: str,
    server: McpServer,
    catalog_generation: int,
    protocol_version: str | None,
    prepared: list[dict[str, Any]],
    tools_list_changed_seen: bool,
    record_tool_revision: Callable[..., tuple[McpTool, McpToolRevision, bool]],
    emit_event: Callable[..., Any],
) -> dict[str, Any]:
    created_revisions = 0
    observed_tool_ids: set[str] = set()
    try:
        for item in prepared:
            tool, _, created = record_tool_revision(
                db,
                owner_subject=owner_subject,
                actor_subject=actor_subject,
                server_id=server.id,
                upstream_name=item["upstream_name"],
                input_schema=item["input_schema"],
                output_schema=item["output_schema"],
                title=item["title"],
                description=item["description"],
                annotations=item["annotations"],
                protocol_version=protocol_version,
                catalog_generation=catalog_generation,
                icons=item["icons"],
                execution=item["execution"],
                component_meta=item["component_meta"],
                commit=False,
                emit_revision_event=False,
                update_server_catalog=False,
            )
            observed_tool_ids.add(tool.id)
            created_revisions += int(created)
        missing = (
            db.query(McpTool)
            .filter(
                McpTool.owner_subject == owner_subject,
                McpTool.server_id == server.id,
                McpTool.lifecycle_state == "active",
            )
            .all()
        )
        missing_count = 0
        now = utcnow()
        for tool in missing:
            if tool.id in observed_tool_ids:
                continue
            tool.lifecycle_state = "missing"
            tool.version += 1
            tool.updated_at = now
            missing_count += 1
        server.catalog_generation = catalog_generation
        server.last_catalog_refreshed_at = now
        server.status = "online"
        server.negotiated_protocol_version = protocol_version
        server.last_connected_at = now
        server.updated_at = now
        emit_event(
            db,
            event_type="gateway.mcp.catalog.refreshed.v1",
            actor_subject=actor_subject,
            owner_subject=owner_subject,
            action="reconciled",
            resource_type="mcp_server",
            resource_id=server.id,
            payload={
                "server_id": server.id,
                "catalog_generation": catalog_generation,
                "tool_count": len(prepared),
                "protocol_version": protocol_version,
                "created_revision_count": created_revisions,
                "missing_tool_count": missing_count,
                "tools_list_changed_seen": tools_list_changed_seen,
            },
            commit=False,
        )
        db.commit()
        db.refresh(server)
        return {
            "server": server,
            "tool_count": len(prepared),
            "created_revision_count": created_revisions,
            "missing_tool_count": missing_count,
        }
    except Exception:
        db.rollback()
        raise
