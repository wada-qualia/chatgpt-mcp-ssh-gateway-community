from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from .config import Settings
    from .mcp_upstream import UpstreamMcpManager
    from .models import User


@dataclass(frozen=True, slots=True)
class McpExecutionContext:
    user: User
    db: Session
    settings: Settings
    upstream: UpstreamMcpManager
    tool_call_id: str | None = None
    chat_context_id: str | None = None
