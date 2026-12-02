from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from gateway_api import mcp_inventory_dispatch as inventory
from gateway_api import mcp_ssh_dispatch as ssh
from gateway_api.mcp_execution_context import McpExecutionContext
from gateway_api.routers import mcp


def context(
    db: object | None = None, *, ssh_enabled: bool = True
) -> McpExecutionContext:
    return McpExecutionContext(
        user=SimpleNamespace(subject="owner-1", username="operator"),
        db=db if db is not None else MagicMock(),
        settings=SimpleNamespace(
            gateway_ssh_enabled=ssh_enabled,
            ssh_allowed_actions=["home_list", "probe"],
            max_file_read_bytes=4,
        ),
        upstream=object(),
        tool_call_id="call-1",
        chat_context_id="context-1",
    )


def ssh_ports(device: object | None = None) -> ssh.SshToolPorts:
    owned = device or SimpleNamespace(
        id="device-1",
        owner_subject="owner-1",
        status="unknown",
        host="host.example",
        port=22,
    )
    return ssh.SshToolPorts(
        visible_device=MagicMock(return_value=owned),
        device_payload=MagicMock(return_value={"device_id": "device-1"}),
        bounded_timeout=MagicMock(return_value=12),
        status_from_exception=MagicMock(return_value="unreachable"),
        validate_raw_command=MagicMock(return_value="pwd"),
        action_command=MagicMock(return_value="pwd"),
        verify_connection=MagicMock(return_value="verified"),
        run_monitored=AsyncMock(return_value=SimpleNamespace(exit_code=0)),
        wrap_result=MagicMock(side_effect=lambda payload: {"payload": payload}),
        command_result=MagicMock(return_value={"result": "command"}),
    )


def test_ssh_dispatch_rejects_disabled_before_lookup() -> None:
    ports = ssh_ports()
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            ssh.dispatch_ssh_tool(
                "ssh_device_info", {}, context(ssh_enabled=False), ports
            )
        )
    assert error.value.status_code == 404
    ports.visible_device.assert_not_called()


def test_ssh_dispatch_retains_owner_lookup_and_read_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    authorization = MagicMock()
    monkeypatch.setattr(ssh, "enforce", authorization)
    ports = ssh_ports()
    ctx = context()

    result = asyncio.run(
        ssh.dispatch_ssh_tool("ssh_device_info", {"device_id": "device-1"}, ctx, ports)
    )
    assert result == {"payload": {"device_id": "device-1"}}
    ports.visible_device.assert_called_once_with("device-1", ctx.user, ctx.db)
    authorization.assert_called_once_with(ctx.user, action="read")


def test_ssh_dispatch_preserves_verified_audit_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device = SimpleNamespace(
        id="device-1",
        owner_subject="owner-1",
        status="unverified",
        host="host.example",
        port=22,
    )
    ports = ssh_ports(device)
    loader = MagicMock(return_value="credentials")
    emit = MagicMock()
    monkeypatch.setattr(ssh, "load_device_credentials", loader)
    monkeypatch.setattr(ssh, "emit_event", emit)
    ctx = context()

    result = asyncio.run(
        ssh.dispatch_ssh_tool(
            "ssh_device_check_connection",
            {"device_id": "device-1"},
            ctx,
            ports,
        )
    )

    assert result["payload"]["status"] == "verified"
    loader.assert_called_once_with(device, ctx.db)
    ports.verify_connection.assert_called_once_with(
        device, "credentials", timeout_seconds=12
    )
    assert (
        emit.call_args.kwargs["event_type"] == "gateway.device.connection_verified.v1"
    )
    assert emit.call_args.kwargs["actor_subject"] == "owner-1"
    assert emit.call_args.kwargs["commit"] is False
    ctx.db.flush.assert_called_once()
    ctx.db.commit.assert_called_once()


def test_ssh_dispatch_preserves_action_and_context() -> None:
    ports = ssh_ports()
    ctx = context()
    result = asyncio.run(
        ssh.dispatch_ssh_tool(
            "ssh_device_read_home",
            {"device_id": "device-1", "background": True, "session_name": "probe"},
            ctx,
            ports,
        )
    )

    assert result == {"result": "command"}
    assert ports.run_monitored.await_args.kwargs["action"] == "home_list"
    assert ports.run_monitored.await_args.kwargs["chat_context_id"] == "context-1"
    assert ports.run_monitored.await_args.kwargs["background"] is True
    assert ports.command_result.call_args.kwargs["extra"] == {
        "device_id": "device-1",
        "action": "home_list",
    }


def test_ssh_dispatch_rejects_unsupported_action() -> None:
    ports = ssh_ports()
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            ssh.dispatch_ssh_tool(
                "ssh_device_run_action",
                {"device_id": "device-1", "action": "unsafe"},
                context(),
                ports,
            )
        )
    assert error.value.status_code == 400
    ports.run_monitored.assert_not_awaited()


def test_ssh_dispatch_rejects_unknown_tool() -> None:
    with pytest.raises(ValueError, match="Unsupported SSH tool"):
        asyncio.run(ssh.dispatch_ssh_tool("not-a-tool", {}, context(), ssh_ports()))


def inventory_ports(root: Path) -> inventory.InventoryToolPorts:
    return inventory.InventoryToolPorts(
        workspace_path=MagicMock(return_value=root),
        safe_path=lambda user, settings, name: (root / name).resolve(),
        relative_or_dot=lambda base, target: str(target.relative_to(base))
        if target != base
        else ".",
        ssh_tree=MagicMock(return_value=[]),
        ssh_payload=MagicMock(side_effect=lambda item: {"id": item.id}),
        docker_payload=MagicMock(side_effect=lambda item: {"id": item.id}),
        thin_payload=MagicMock(side_effect=lambda item: {"id": item.id}),
        file_change_payload=MagicMock(side_effect=lambda item: {"id": item.id}),
    )


def test_inventory_dispatch_list_resources_retains_owner_filters(
    tmp_path: Path,
) -> None:
    db = MagicMock()
    query = db.query.return_value
    query.filter.return_value = query
    query.order_by.return_value = query
    query.all.return_value = [SimpleNamespace(id="resource-1")]
    ctx = context(db)
    result = inventory.dispatch_inventory_tool(
        "list_resources", {}, ctx, inventory_ports(tmp_path)
    )
    assert result["devices"] == 1
    assert result["docker_workspaces"] == 1
    assert result["thin_clients"] == 1
    assert result["ssh_devices"] == [{"id": "resource-1"}]
    assert db.query.call_count == 3
    assert query.filter.call_count == 3


def test_inventory_dispatch_file_changes_scopes_and_limits(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db = MagicMock()
    query = db.query.return_value
    query.filter.return_value = query
    query.order_by.return_value = query
    query.limit.return_value = query
    query.all.return_value = [SimpleNamespace(id="change-1")]
    authorize = MagicMock()
    monkeypatch.setattr(inventory, "enforce", authorize)
    ctx = context(db)
    result = inventory.dispatch_inventory_tool(
        "file_changes_list",
        {"limit": 9999, "origin": "thin_client", "resource_id": "client-1"},
        ctx,
        inventory_ports(tmp_path),
    )
    assert result == {"changes": [{"id": "change-1"}]}
    authorize.assert_called_once_with(ctx.user, action="read")
    assert query.filter.call_count == 4
    query.limit.assert_called_once_with(500)


def test_inventory_dispatch_file_read_is_bounded(tmp_path: Path) -> None:
    target = tmp_path / "sample.txt"
    target.write_text("abcdef", encoding="utf-8")
    result = inventory.dispatch_inventory_tool(
        "read_file",
        {"path": "sample.txt"},
        context(),
        inventory_ports(tmp_path),
    )
    assert result == {"path": "sample.txt", "content": "abcd", "truncated": True}


def test_inventory_dispatch_list_files_preserves_shape(tmp_path: Path) -> None:
    (tmp_path / "b.txt").write_text("ok", encoding="utf-8")
    (tmp_path / "a").mkdir()
    result = inventory.dispatch_inventory_tool(
        "list_files", {"path": "."}, context(), inventory_ports(tmp_path)
    )
    assert result["path"] == "."
    assert result["entries"] == [
        {"path": "a", "kind": "dir", "size": None},
        {"path": "b.txt", "kind": "file", "size": 2},
    ]


def test_inventory_dispatch_missing_file_is_not_found(tmp_path: Path) -> None:
    with pytest.raises(HTTPException) as error:
        inventory.dispatch_inventory_tool(
            "read_file", {"path": "missing"}, context(), inventory_ports(tmp_path)
        )
    assert error.value.status_code == 404


def test_router_keeps_existing_mcp_ssh_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatched = AsyncMock(
        return_value={
            "content": [{"type": "text", "text": "ok"}],
            "structuredContent": {"ok": True},
            "isError": False,
        }
    )
    monkeypatch.setattr(mcp, "dispatch_ssh_tool", dispatched)
    ctx = context()
    result = asyncio.run(
        mcp._call_tool(
            "ssh_device_info",
            {"device_id": "device-1"},
            ctx.user,
            ctx.db,
            ctx.settings,
            upstream=ctx.upstream,
        )
    )
    assert result == dispatched.return_value
    assert dispatched.await_args.args[0] == "ssh_device_info"
