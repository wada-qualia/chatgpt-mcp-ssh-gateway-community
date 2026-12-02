from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from mcp import types
from mcp.shared.exceptions import MCPError

from gateway_api import mcp_upstream_catalog as catalog
from gateway_api.mcp_upstream import (
    UpstreamMcpError,
    UpstreamMcpManager,
    _list_session_prompt_catalog,
    _list_session_prompt_catalog_stable,
    _list_session_resource_catalog,
    _record_upstream_catalog_change_notification,
)


def tool(name: str) -> types.Tool:
    return types.Tool(
        name=name,
        description=f"tool {name}",
        inputSchema={"type": "object", "properties": {"value": {"type": "integer"}}},
    )


class ToolSession:
    def __init__(self, *, empty: bool = False) -> None:
        self.cursors: list[str | None] = []
        self.empty = empty

    async def list_tools(self, *, params: Any = None) -> Any:
        cursor = getattr(params, "cursor", None) if params else None
        self.cursors.append(cursor)
        if self.empty:
            return SimpleNamespace(tools=[], next_cursor=None)
        if cursor is None:
            return SimpleNamespace(tools=[tool("first")], next_cursor="next")
        return SimpleNamespace(tools=[tool("second")], next_cursor=None)


def test_catalog_imports_preserve_legacy_identity() -> None:
    assert _list_session_prompt_catalog is catalog._list_session_prompt_catalog
    assert (
        _list_session_prompt_catalog_stable
        is catalog._list_session_prompt_catalog_stable
    )
    assert _list_session_resource_catalog is catalog._list_session_resource_catalog
    assert (
        _record_upstream_catalog_change_notification
        is catalog._record_upstream_catalog_change_notification
    )


def test_tool_listing_preserves_pagination_and_order() -> None:
    session = ToolSession()
    result = asyncio.run(catalog.list_session_tools(session))
    assert [item.name for item in result] == ["first", "second"]
    assert session.cursors == [None, "next"]


def test_tool_listing_supports_empty_catalog() -> None:
    session = ToolSession(empty=True)
    assert asyncio.run(catalog.list_session_tools(session)) == []
    assert session.cursors == [None]


def test_projected_tool_descriptor_preserves_existing_fields() -> None:
    projected = catalog.project_session_tool_catalog([tool("alpha")])
    assert projected == [
        {
            "upstream_name": "alpha",
            "input_schema": {
                "type": "object",
                "properties": {"value": {"type": "integer"}},
            },
            "output_schema": None,
            "title": None,
            "description": "tool alpha",
            "annotations": {},
            "icons": [],
            "execution": {},
            "component_meta": {},
        }
    ]


def test_manager_lookup_still_uses_catalog_pagination() -> None:
    session = ToolSession()
    manager = UpstreamMcpManager(public_base_url="https://gateway.example.test")
    matched = asyncio.run(manager._find_upstream_tool(session, "second"))
    assert matched.name == "second"
    assert session.cursors == [None, "next"]


def test_missing_tool_retains_404_contract() -> None:
    session = ToolSession()
    manager = UpstreamMcpManager(public_base_url="https://gateway.example.test")
    with pytest.raises(UpstreamMcpError) as captured:
        asyncio.run(manager._find_upstream_tool(session, "missing"))
    assert captured.value.code == "MCP_TOOL_NOT_FOUND"
    assert captured.value.http_status == 404
    assert session.cursors == [None, "next"]


def test_invalid_resource_response_fails_closed() -> None:
    class Broken:
        async def list_resources(self, *, params: Any = None) -> Any:
            return SimpleNamespace(resources=None, next_cursor=None)

        async def list_resource_templates(self, *, params: Any = None) -> Any:
            return SimpleNamespace(resource_templates=[], next_cursor=None)

    with pytest.raises(UpstreamMcpError) as captured:
        asyncio.run(catalog._list_session_resource_catalog(Broken()))
    assert captured.value.code == "MCP_PROTOCOL_MISMATCH"
    assert captured.value.http_status == 422


def test_invalid_prompt_response_fails_closed() -> None:
    class Broken:
        async def list_prompts(self, *, params: Any = None) -> Any:
            return SimpleNamespace(prompts={}, next_cursor=None)

    with pytest.raises(UpstreamMcpError) as captured:
        asyncio.run(catalog._list_session_prompt_catalog(Broken()))
    assert captured.value.code == "MCP_PROTOCOL_MISMATCH"
    assert captured.value.http_status == 422


def test_prompt_catalog_limit_still_5000() -> None:
    value = SimpleNamespace(model_dump=lambda **_: {"name": "prompt"})

    class Oversized:
        async def list_prompts(self, *, params: Any = None) -> Any:
            return SimpleNamespace(prompts=[value] * 5001, next_cursor=None)

    with pytest.raises(UpstreamMcpError) as captured:
        asyncio.run(catalog._list_session_prompt_catalog(Oversized()))
    assert captured.value.code == "MCP_PROMPT_CATALOG_TOO_LARGE"
    assert captured.value.http_status == 422


def test_missing_resource_methods_remain_legacy_compatible() -> None:
    class Legacy:
        async def list_resources(self, *, params: Any = None) -> Any:
            raise MCPError(-32601, "Method not found")

        async def list_resource_templates(self, *, params: Any = None) -> Any:
            raise MCPError(-32601, "Method not found")

    resources, templates = asyncio.run(catalog._list_session_resource_catalog(Legacy()))
    assert resources == []
    assert templates == []


def test_tool_and_prompt_notifications_preserve_distinct_events() -> None:
    tools_changed = asyncio.Event()
    prompts_changed = asyncio.Event()
    catalog._record_upstream_catalog_change_notification(
        types.ToolListChangedNotification(),
        tools_changed=tools_changed,
        prompts_changed=prompts_changed,
    )
    assert tools_changed.is_set()
    assert not prompts_changed.is_set()
    catalog._record_upstream_catalog_change_notification(
        types.PromptListChangedNotification(),
        tools_changed=tools_changed,
        prompts_changed=prompts_changed,
    )
    assert prompts_changed.is_set()
