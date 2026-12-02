from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from gateway_api import mcp_docker_dispatch as docker
from gateway_api import mcp_thin_client_dispatch as thin
from gateway_api.mcp_execution_context import McpExecutionContext
from gateway_api.routers import mcp


def execution_context(
    db: MagicMock | None = None,
    *,
    docker_enabled: bool = True,
) -> McpExecutionContext:
    return McpExecutionContext(
        user=SimpleNamespace(subject="owner-1", username="operator"),
        db=db if db is not None else MagicMock(),
        settings=SimpleNamespace(gateway_docker_enabled=docker_enabled),
        upstream=object(),
        tool_call_id="call-1",
        chat_context_id="chat-1",
    )


def docker_workspace(owner: str = "owner-1") -> SimpleNamespace:
    return SimpleNamespace(
        id="workspace-1",
        owner_subject=owner,
        container_id="container-1",
        container_name="gw-operator-old-workspa",
        name="old",
        description="existing",
        meta={},
        status="running",
    )


def docker_ports(adapter: MagicMock | None = None) -> docker.DockerToolPorts:
    adapter = adapter if adapter is not None else MagicMock()
    adapter.stop_workspace.return_value = SimpleNamespace(
        status="stopped", detail="stopped safely"
    )
    adapter.start_workspace.return_value = SimpleNamespace(
        status="running", detail="started safely"
    )
    adapter.remove_workspace.return_value = "deleted safely"
    return docker.DockerToolPorts(
        adapter_factory=MagicMock(return_value=adapter),
        safe_container_name=MagicMock(return_value="gw-renamed"),
        wrap_result=MagicMock(side_effect=lambda result, **kwargs: result),
        command_result=MagicMock(return_value={"command": "executed"}),
    )


def test_docker_dispatch_rejects_foreign_workspace_before_adapter() -> None:
    db = MagicMock()
    db.get.return_value = docker_workspace(owner="another-owner")
    ctx = execution_context(db)
    ports = docker_ports()
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            docker.dispatch_docker_tool("docker_workspace_delete", {}, ctx, ports)
        )
    assert error.value.status_code == 404
    ports.adapter_factory.assert_not_called()
    db.delete.assert_not_called()


def test_docker_exec_checks_disabled_flag_before_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    db.get.return_value = docker_workspace()
    ports = docker_ports()
    run = AsyncMock()
    monkeypatch.setattr(docker.monitoring_service, "run_local_command", run)
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            docker.dispatch_docker_tool(
                "docker_workspace_exec",
                {"workspace_id": "workspace-1", "command": "pwd"},
                execution_context(db, docker_enabled=False),
                ports,
            )
        )
    assert error.value.status_code == 400
    assert error.value.detail == "Docker execution disabled"
    run.assert_not_awaited()


def test_docker_exec_preserves_monitored_command_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    db.get.return_value = docker_workspace()
    ports = docker_ports()
    run = AsyncMock(return_value=SimpleNamespace(exit_code=0))
    monkeypatch.setattr(docker.monitoring_service, "run_local_command", run)
    result = asyncio.run(
        docker.dispatch_docker_tool(
            "docker_workspace_exec",
            {
                "workspace_id": "workspace-1",
                "command": "pwd",
                "workdir": "/app",
                "background": True,
                "session_name": "test-exec",
            },
            execution_context(db),
            ports,
        )
    )

    assert result == {"command": "executed"}
    kwargs = run.await_args.kwargs
    assert kwargs["owner_subject"] == "owner-1"
    assert kwargs["resource_id"] == "workspace-1"
    assert kwargs["origin"] == "docker"
    assert kwargs["chat_context_id"] == "chat-1"
    assert kwargs["args"] == [
        "docker",
        "exec",
        "-w",
        "/app",
        "container-1",
        "sh",
        "-lc",
        "pwd",
    ]
    assert kwargs["background"] is True
    assert kwargs["session_name"] == "test-exec"
    assert ports.command_result.call_args.kwargs["extra"] == {
        "workspace_id": "workspace-1",
        "workdir": "/app",
    }


def test_docker_update_preserves_audit_and_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    workspace = docker_workspace()
    db.get.return_value = workspace
    ports = docker_ports()
    emit = MagicMock()
    monkeypatch.setattr(docker, "emit_event", emit)
    result = asyncio.run(
        docker.dispatch_docker_tool(
            "docker_workspace_update",
            {"workspace_id": "workspace-1", "name": "new"},
            execution_context(db),
            ports,
        )
    )

    assert workspace.name == "new"
    assert workspace.container_name == "gw-renamed"
    assert result["name"] == "new"
    assert emit.call_args.kwargs["event_type"] == "gateway.workspace.changed.v1"
    assert emit.call_args.kwargs["action"] == "updated"
    assert emit.call_args.kwargs["commit"] is False
    db.flush.assert_called_once()
    db.commit.assert_called_once()


@pytest.mark.parametrize(
    ("name", "expected_action", "expected_status"),
    [
        ("docker_workspace_stop", "stopped", "stopped"),
        ("docker_workspace_start", "started", "running"),
    ],
)
def test_docker_lifecycle_preserves_owner_audit(
    name: str,
    expected_action: str,
    expected_status: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    workspace = docker_workspace()
    db.get.return_value = workspace
    ports = docker_ports()
    emit = MagicMock()
    monkeypatch.setattr(docker, "emit_event", emit)

    result = asyncio.run(
        docker.dispatch_docker_tool(
            name, {"workspace_id": "workspace-1"}, execution_context(db), ports
        )
    )

    assert result == {"workspace_id": "workspace-1", "status": expected_status}
    assert emit.call_args.kwargs["actor_subject"] == "owner-1"
    assert emit.call_args.kwargs["action"] == expected_action
    assert emit.call_args.kwargs["commit"] is False
    db.commit.assert_called_once()


def test_docker_delete_preserves_audit_and_db_delete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    workspace = docker_workspace()
    db.get.return_value = workspace
    ports = docker_ports()
    emit = MagicMock()
    monkeypatch.setattr(docker, "emit_event", emit)
    result = asyncio.run(
        docker.dispatch_docker_tool(
            "docker_workspace_delete",
            {"workspace_id": "workspace-1"},
            execution_context(db),
            ports,
        )
    )

    assert result == {
        "workspace_id": "workspace-1",
        "deleted": True,
        "detail": "deleted safely",
    }
    db.delete.assert_called_once_with(workspace)
    assert emit.call_args.kwargs["action"] == "deleted"
    db.commit.assert_called_once()


def thin_client(owner: str = "owner-1") -> SimpleNamespace:
    return SimpleNamespace(
        id="client-1",
        owner_subject=owner,
        hostname="workstation",
        directory="/srv/workspace",
    )


def thin_ports() -> thin.ThinClientToolPorts:
    return thin.ThinClientToolPorts(
        bounded_timeout=MagicMock(return_value=12),
        wrap_result=MagicMock(
            side_effect=lambda payload, **kwargs: {"payload": payload, **kwargs}
        ),
        command_result=MagicMock(return_value={"command": "finished"}),
    )


def test_thin_client_rejects_foreign_owner_before_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    db.get.return_value = thin_client("other-owner")
    request = AsyncMock()
    monkeypatch.setattr(thin.thin_client_manager, "request", request)
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            thin.dispatch_thin_client_tool(
                "thin_client_list_files",
                {"client_id": "client-1"},
                execution_context(db),
                thin_ports(),
            )
        )
    assert error.value.status_code == 404
    request.assert_not_awaited()


def test_thin_client_list_files_preserves_payload_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    db.get.return_value = thin_client()
    request = AsyncMock(
        return_value={"ok": True, "result": {"entries": [{"path": "a"}]}}
    )
    monkeypatch.setattr(thin.thin_client_manager, "request", request)
    result = asyncio.run(
        thin.dispatch_thin_client_tool(
            "thin_client_list_files",
            {"client_id": "client-1", "path": "."},
            execution_context(db),
            thin_ports(),
        )
    )

    assert result["payload"] == {
        "client_id": "client-1",
        "root": "/srv/workspace",
        "entries": [{"path": "a"}],
    }
    request.assert_awaited_once_with(
        "client-1",
        tool="list_files",
        arguments={"path": "."},
        timeout_seconds=12,
    )


def test_thin_client_browser_preserves_image_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    db.get.return_value = thin_client()
    request = AsyncMock(
        return_value={
            "ok": True,
            "result": {
                "title": "Preview",
                "image_base64": "Zm9v",
                "mime_type": "image/png",
            },
        }
    )
    monkeypatch.setattr(thin.thin_client_manager, "request", request)
    result = asyncio.run(
        thin.dispatch_thin_client_tool(
            "thin_client_browser_screenshot",
            {"client_id": "client-1", "page_id": "page-1"},
            execution_context(db),
            thin_ports(),
        )
    )

    assert result["payload"] == {"client_id": "client-1", "title": "Preview"}
    assert result["extra_content"] == [
        {"type": "image", "data": "Zm9v", "mimeType": "image/png"}
    ]
    assert request.await_args.kwargs["arguments"] == {"page_id": "page-1"}


def test_thin_client_run_monitored_command_preserves_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    db.get.return_value = thin_client()
    request = AsyncMock(return_value={"ok": True, "result": {"status": "running"}})
    create = MagicMock(return_value=SimpleNamespace(id="session-1"))
    wait = AsyncMock(return_value=SimpleNamespace(exit_code=0))
    monkeypatch.setattr(thin.thin_client_manager, "request", request)
    monkeypatch.setattr(thin.monitoring_service, "create_session", create)
    monkeypatch.setattr(thin.monitoring_service, "wait_for_existing_session", wait)

    result = asyncio.run(
        thin.dispatch_thin_client_tool(
            "thin_client_run_command",
            {"client_id": "client-1", "command": "pwd", "cwd": ".", "background": True},
            execution_context(db),
            thin_ports(),
        )
    )

    assert result == {"command": "finished"}
    assert create.call_args.kwargs["chat_context_id"] == "chat-1"
    request.assert_awaited_once_with(
        "client-1",
        tool="run_monitored_command",
        arguments={
            "session_id": "session-1",
            "command": "pwd",
            "cwd": ".",
            "timeout_seconds": 12,
        },
        timeout_seconds=10,
    )
    assert wait.await_args.kwargs["background"] is True


def test_thin_client_run_failure_marks_session_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    db.get.return_value = thin_client()
    request = AsyncMock(return_value={"ok": False, "error": "disconnected"})
    create = MagicMock(return_value=SimpleNamespace(id="session-1"))
    finish = MagicMock()
    monkeypatch.setattr(thin.thin_client_manager, "request", request)
    monkeypatch.setattr(thin.monitoring_service, "create_session", create)
    monkeypatch.setattr(thin.monitoring_service, "finish_session", finish)

    result = asyncio.run(
        thin.dispatch_thin_client_tool(
            "thin_client_run_command",
            {"client_id": "client-1", "command": "pwd"},
            execution_context(db),
            thin_ports(),
        )
    )

    assert result["is_error"] is True
    finish.assert_called_once_with(
        "session-1",
        status_value="failed",
        exit_code=None,
        meta={"error": "disconnected"},
    )


def test_thin_client_write_requires_existing_guarded_router_path() -> None:
    with pytest.raises(ValueError, match="Unsupported thin-client dispatch"):
        asyncio.run(
            thin.dispatch_thin_client_tool(
                "thin_client_write_file",
                {"client_id": "client-1"},
                execution_context(),
                thin_ports(),
            )
        )


def test_router_delegates_docker_and_nonwrite_thin_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docker_call = AsyncMock(
        return_value={"isError": False, "structuredContent": {"ok": True}}
    )
    thin_call = AsyncMock(
        return_value={"isError": False, "structuredContent": {"ok": True}}
    )
    monkeypatch.setattr(mcp, "dispatch_docker_tool", docker_call)
    monkeypatch.setattr(mcp, "dispatch_thin_client_tool", thin_call)
    ctx = execution_context()
    for name, mock in [
        ("docker_workspace_update", docker_call),
        ("thin_client_read_file", thin_call),
    ]:
        result = asyncio.run(
            mcp._call_tool(
                name, {}, ctx.user, ctx.db, ctx.settings, upstream=ctx.upstream
            )
        )
        assert result["structuredContent"] == {"ok": True}
        assert mock.await_args.args[0] == name
