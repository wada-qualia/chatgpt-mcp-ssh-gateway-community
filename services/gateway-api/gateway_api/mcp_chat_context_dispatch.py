from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from .chat_context_telemetry import ChatContextTelemetry
from .config import Settings
from .mcp_chat_context import (
    McpChatContextAdmissionError,
    refresh_chat_context,
    start_chat_context,
    update_chat_context,
)

CHAT_CONTEXT_TOOL_NAMES = frozenset(
    {"chat_context_start", "chat_context_update", "chat_context_refresh"}
)


@dataclass(frozen=True)
class ChatContextToolOutcome:
    payload: dict[str, Any]
    is_error: bool = False


def dispatch_chat_context_tool(
    name: str,
    args: dict[str, Any],
    *,
    owner_subject: str,
    db: Session,
    settings: Settings,
    telemetry: ChatContextTelemetry | None = None,
) -> ChatContextToolOutcome:
    if name not in CHAT_CONTEXT_TOOL_NAMES:
        raise ValueError(f"Unsupported chat context tool: {name}")

    try:
        if name == "chat_context_start":
            payload = start_chat_context(
                db,
                settings,
                owner_subject=owner_subject,
                title=args.get("title"),
                model_id=args.get("model_id"),
                telemetry=telemetry,
            )
        elif name == "chat_context_update":
            payload = update_chat_context(
                db,
                settings,
                owner_subject=owner_subject,
                code=args.get("chat_context"),
                title=args.get("title"),
                model_id=args.get("model_id"),
                telemetry=telemetry,
            )
        else:
            previous_chat_context = args.get("previous_chat_context")
            if not isinstance(previous_chat_context, str):
                if telemetry is not None:
                    telemetry.record_rejection("invalid")
                raise McpChatContextAdmissionError(
                    error_code="CHAT_CONTEXT_INVALID",
                    message=(
                        "Previous ATLAS chat context must contain exactly four "
                        "Base62 characters."
                    ),
                    recovery_tool="chat_context_start",
                    retry_original_call=False,
                )
            payload = refresh_chat_context(
                db,
                settings,
                owner_subject=owner_subject,
                previous_chat_context=previous_chat_context,
                telemetry=telemetry,
            )
    except McpChatContextAdmissionError as exc:
        return ChatContextToolOutcome(payload=exc.payload(), is_error=True)

    return ChatContextToolOutcome(payload=payload)
