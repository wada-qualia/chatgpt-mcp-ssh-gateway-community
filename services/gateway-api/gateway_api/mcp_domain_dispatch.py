from __future__ import annotations

from typing import Any, Literal

from .agent_autonomy_tools import agent_autonomy_tool_names, call_agent_autonomy_tool
from .agent_collaboration_tools import (
    agent_collaboration_tool_names,
    call_agent_collaboration_tool,
)
from .agent_coordination_tools import (
    agent_coordination_tool_names,
    call_agent_coordination_tool,
)
from .mcp_execution_context import McpExecutionContext
from .mcp_federation_broker import (
    call_mcp_federation_broker_tool,
    mcp_federation_broker_tool_names,
)

DomainToolFamily = Literal["collaboration", "coordination", "autonomy", "federation"]


def resolve_domain_tool_family(name: str) -> DomainToolFamily | None:
    if name in agent_collaboration_tool_names():
        return "collaboration"
    if name in agent_coordination_tool_names():
        return "coordination"
    if name in agent_autonomy_tool_names():
        return "autonomy"
    if name in mcp_federation_broker_tool_names():
        return "federation"
    return None


async def dispatch_domain_tool(
    family: DomainToolFamily,
    name: str,
    args: dict[str, Any],
    context: McpExecutionContext,
) -> dict[str, Any]:
    if family == "collaboration":
        return await call_agent_collaboration_tool(name, args, context.user, context.db)
    if family == "coordination":
        return await call_agent_coordination_tool(name, args, context.user, context.db)
    if family == "autonomy":
        return await call_agent_autonomy_tool(name, args, context.user, context.db)
    if family == "federation":
        return await call_mcp_federation_broker_tool(
            name,
            args,
            user=context.user,
            db=context.db,
            upstream=context.upstream,
            preparation_ttl_seconds=(
                context.settings.gateway_mcp_action_preparation_ttl_seconds
            ),
            gateway_tool_call_id=context.tool_call_id,
        )
    raise ValueError(f"Unsupported MCP tool family: {family}")
