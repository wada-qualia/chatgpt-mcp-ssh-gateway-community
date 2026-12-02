from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from .mcp_execution_context import McpExecutionContext
from .models import CommandSession
from .monitoring import monitoring_service
from .thin_client_control import thin_client_manager

MONITORING_TOOL_NAMES = frozenset(
    {
        "monitoring_list_sessions",
        "monitoring_get_session",
        "monitoring_read_output",
        "monitoring_terminate_session",
    }
)


def session_payload(session: CommandSession) -> dict[str, Any]:
    return {
        "session_id": session.id,
        "origin": session.origin,
        "resource_id": session.resource_id,
        "name": session.name,
        "command": session.command,
        "cwd": session.cwd,
        "status": session.status,
        "pid": session.pid,
        "exit_code": session.exit_code,
        "line_count": session.line_count,
        "truncated": session.truncated,
        "created_at": session.created_at.isoformat(),
        "started_at": session.started_at.isoformat(),
        "completed_at": session.completed_at.isoformat()
        if session.completed_at
        else None,
        "updated_at": session.updated_at.isoformat(),
    }


def visible_session(
    context: McpExecutionContext,
    session_id: str,
) -> CommandSession:
    session = context.db.get(CommandSession, session_id)
    if (
        session is None
        or session.owner_subject != context.user.subject
        or (
            context.chat_context_id is not None
            and session.chat_context_id != context.chat_context_id
        )
    ):
        raise HTTPException(status_code=404, detail="Command session not found")
    return session


async def dispatch_monitoring_tool(
    name: str,
    args: dict[str, Any],
    context: McpExecutionContext,
) -> dict[str, Any]:
    if name not in MONITORING_TOOL_NAMES:
        raise ValueError(f"Unsupported monitoring tool: {name}")

    if name == "monitoring_list_sessions":
        query = context.db.query(CommandSession).filter(
            CommandSession.owner_subject == context.user.subject
        )
        if context.chat_context_id is not None:
            query = query.filter(
                CommandSession.chat_context_id == context.chat_context_id
            )
        if args.get("status"):
            query = query.filter(CommandSession.status == str(args.get("status")))
        sessions = [
            session_payload(session)
            for session in query.order_by(CommandSession.updated_at.desc())
            .limit(20)
            .all()
        ]
        return {"sessions": sessions}

    session = visible_session(context, str(args.get("session_id", "")))
    if name == "monitoring_get_session":
        return {"session": session_payload(session)}
    if name == "monitoring_read_output":
        output = monitoring_service.output_window(
            context.db,
            session=session,
            start_line=(
                int(args["start_line"]) if args.get("start_line") is not None else None
            ),
            limit=int(args["limit"]) if args.get("limit") is not None else None,
            tail=int(args["tail"]) if args.get("tail") is not None else None,
            owner_subject=context.user.subject,
            reason="explicit_read",
            tool_call_id=context.tool_call_id,
        )
        return {"output": output}

    if session.origin == "thin_client" and session.resource_id:
        try:
            await thin_client_manager.request(
                session.resource_id,
                tool="terminate_session",
                arguments={
                    "session_id": session.id,
                    "force": bool(args.get("force", False)),
                },
                timeout_seconds=10,
            )
        except HTTPException as exc:
            monitoring_service.finish_session(
                session.id,
                status_value="lost",
                exit_code=None,
                meta={"terminate_error": str(exc.detail)},
            )
            context.db.expire_all()
            session = context.db.get(CommandSession, session.id)
            if session is None:
                raise HTTPException(
                    status_code=404, detail="Command session not found"
                ) from exc
            return {"session": session_payload(session)}
    session = await monitoring_service.terminate(
        context.db,
        session=session,
        force=bool(args.get("force", False)),
    )
    return {"session": session_payload(session)}
