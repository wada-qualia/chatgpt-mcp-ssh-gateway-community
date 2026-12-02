from __future__ import annotations

import asyncio
from typing import Any

from mcp import ClientSession, types
from mcp.shared.exceptions import MCPError

from .mcp_rich_fidelity import sdk_tool_descriptor
from .mcp_upstream_errors import UpstreamMcpError


def _sdk_resource_descriptor(value: Any) -> dict[str, Any]:
    if not hasattr(value, "model_dump"):
        raise UpstreamMcpError(
            "MCP_PROTOCOL_MISMATCH",
            "Upstream MCP resource descriptor is not serializable",
            http_status=422,
        )
    payload = value.model_dump(mode="json", by_alias=True, exclude_none=True)
    if not isinstance(payload, dict):
        raise UpstreamMcpError(
            "MCP_PROTOCOL_MISMATCH",
            "Upstream MCP resource descriptor is invalid",
            http_status=422,
        )
    return payload


def _sdk_prompt_descriptor(value: Any) -> dict[str, Any]:
    if not hasattr(value, "model_dump"):
        raise UpstreamMcpError(
            "MCP_PROTOCOL_MISMATCH",
            "Upstream MCP prompt descriptor is not serializable",
            http_status=422,
        )
    payload = value.model_dump(mode="json", by_alias=True, exclude_none=True)
    if not isinstance(payload, dict):
        raise UpstreamMcpError(
            "MCP_PROTOCOL_MISMATCH",
            "Upstream MCP prompt descriptor is invalid",
            http_status=422,
        )
    return payload


async def _list_session_prompt_catalog(
    session: ClientSession,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
        try:
            page = await session.list_prompts(params=params)
        except MCPError as exc:
            if exc.code == -32601:
                return []
            raise
        values = getattr(page, "prompts", None)
        if not isinstance(values, list):
            raise UpstreamMcpError(
                "MCP_PROTOCOL_MISMATCH",
                "Upstream MCP list_prompts response is invalid",
                http_status=422,
            )
        result.extend(_sdk_prompt_descriptor(item) for item in values)
        if len(result) > 5_000:
            raise UpstreamMcpError(
                "MCP_PROMPT_CATALOG_TOO_LARGE",
                "Upstream MCP prompt catalog exceeds 5000 entries",
                http_status=422,
            )
        cursor = page.next_cursor
        if not cursor:
            return result


def _record_upstream_catalog_change_notification(
    message: Any,
    *,
    tools_changed: asyncio.Event,
    prompts_changed: asyncio.Event,
) -> None:
    root = getattr(message, "root", message)
    if isinstance(root, types.ToolListChangedNotification):
        tools_changed.set()
    elif isinstance(root, types.PromptListChangedNotification):
        prompts_changed.set()


async def _list_session_prompt_catalog_stable(
    session: ClientSession,
    *,
    prompts_changed: asyncio.Event,
    max_reloads: int = 2,
) -> tuple[list[dict[str, Any]], bool]:
    snapshot = await _list_session_prompt_catalog(session)
    list_changed_seen = False
    for _ in range(max_reloads):
        await asyncio.sleep(0)
        if not prompts_changed.is_set():
            return snapshot, list_changed_seen
        list_changed_seen = True
        prompts_changed.clear()
        snapshot = await _list_session_prompt_catalog(session)
    await asyncio.sleep(0)
    if prompts_changed.is_set():
        raise UpstreamMcpError(
            "MCP_PROMPT_CATALOG_UNSTABLE",
            "Upstream MCP prompt catalog changed repeatedly during refresh",
            retryable=True,
            http_status=409,
        )
    return snapshot, list_changed_seen


async def _list_session_resource_catalog(
    session: ClientSession,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    async def collect(method_name: str, field_name: str) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
            try:
                page = await getattr(session, method_name)(params=params)
            except MCPError as exc:
                if exc.code == -32601:
                    return []
                raise
            values = getattr(page, field_name, None)
            if not isinstance(values, list):
                raise UpstreamMcpError(
                    "MCP_PROTOCOL_MISMATCH",
                    f"Upstream MCP {method_name} response is invalid",
                    http_status=422,
                )
            result.extend(_sdk_resource_descriptor(item) for item in values)
            if len(result) > 5_000:
                raise UpstreamMcpError(
                    "MCP_RESOURCE_CATALOG_TOO_LARGE",
                    "Upstream MCP resource catalog exceeds 5000 entries",
                    http_status=422,
                )
            cursor = page.next_cursor
            if not cursor:
                return result

    resources = await collect("list_resources", "resources")
    templates = await collect("list_resource_templates", "resource_templates")
    return resources, templates


async def list_session_tools(session: ClientSession) -> list[Any]:
    discovered: list[Any] = []
    cursor: str | None = None
    while True:
        page = await session.list_tools(
            params=types.PaginatedRequestParams(cursor=cursor) if cursor else None
        )
        discovered.extend(page.tools)
        cursor = page.next_cursor
        if not cursor:
            return discovered


def project_session_tool_catalog(discovered: list[Any]) -> list[dict[str, Any]]:
    snapshot: list[dict[str, Any]] = []
    for tool in discovered:
        descriptor = sdk_tool_descriptor(tool)
        snapshot.append(
            {
                "upstream_name": tool.name,
                "input_schema": descriptor["input"],
                "output_schema": descriptor["output"],
                "title": descriptor["title"],
                "description": descriptor["description"],
                "annotations": descriptor["annotations"],
                "icons": descriptor["icons"],
                "execution": descriptor["execution"],
                "component_meta": descriptor["component_meta"],
            }
        )
    return snapshot


async def find_session_tool(session: ClientSession, name: str) -> Any:
    cursor: str | None = None
    while True:
        page = await session.list_tools(
            params=types.PaginatedRequestParams(cursor=cursor) if cursor else None
        )
        for tool in page.tools:
            if tool.name == name:
                return tool
        cursor = page.next_cursor
        if not cursor:
            raise UpstreamMcpError(
                "MCP_TOOL_NOT_FOUND",
                "The upstream tool no longer exists",
                http_status=404,
            )
