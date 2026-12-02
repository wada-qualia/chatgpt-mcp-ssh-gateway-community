from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from gateway_cli.file_cas_lock import FileCasLockError, file_cas_lock

from .agent_coordination import WriteLeaseContext, agent_coordination_service
from .config import Settings
from .mcp_execution_context import McpExecutionContext
from .models import ThinClient, User
from .remote_write_intents import confirm_intent, mark_unknown, prepare_intent
from .thin_client_control import thin_client_manager


@dataclass(frozen=True, slots=True)
class FileWriteToolPorts:
    workspace_path: Callable[[User, Settings], Path]
    safe_path: Callable[[User, Settings, str], Path]
    relative_or_dot: Callable[[Path, Path], str]
    local_git_state: Callable[[Path, str], dict[str, Any]]
    validate_git_state: Callable[[dict[str, Any], WriteLeaseContext], None]
    persist_file_change: Callable[..., Any]
    bounded_timeout: Callable[[Any, Settings], int]
    wrap_result: Callable[..., dict[str, Any]]


def dispatch_server_file_write(
    args: dict[str, Any],
    context: McpExecutionContext,
    ports: FileWriteToolPorts,
) -> dict[str, Any]:
    root = ports.workspace_path(context.user, context.settings)
    target = ports.safe_path(
        context.user, context.settings, str(args.get("path", "."))
    )
    try:
        with file_cas_lock(root, target):
            return _dispatch_server_file_write_locked(
                args, context, ports, root, target
            )
    except FileCasLockError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _dispatch_server_file_write_locked(
    args: dict[str, Any],
    context: McpExecutionContext,
    ports: FileWriteToolPorts,
    root: Path,
    target: Path,
) -> dict[str, Any]:
    user = context.user
    db = context.db
    settings = context.settings
    relative_path = ports.relative_or_dot(root, target)
    lease_context = agent_coordination_service.validate_write_context(
        db,
        owner_subject=user.subject,
        origin="server",
        resource_id=None,
        path=relative_path,
        data=args,
        lock_lease=True,
    )
    if lease_context and not settings.gateway_agent_allow_unverified_git_context:
        worktree = ports.safe_path(user, settings, lease_context.worktree_path)
        ports.validate_git_state(
            ports.local_git_state(worktree, lease_context.base_commit),
            lease_context,
        )
    if target.exists() and not target.is_file():
        raise HTTPException(
            status_code=409, detail="Write path exists and is not a file"
        )
    existed_before = target.is_file()
    before_raw = target.read_bytes() if existed_before else b""
    before_sha256 = hashlib.sha256(before_raw).hexdigest() if existed_before else None
    if lease_context:
        if lease_context.expected_absent and target.exists():
            raise HTTPException(
                status_code=409, detail="File precondition failed: path already exists"
            )
        if (
            lease_context.expected_sha256
            and before_sha256 != lease_context.expected_sha256
        ):
            raise HTTPException(
                status_code=409, detail="File precondition failed: sha256 mismatch"
            )
    raw = str(args.get("content", "")).encode("utf-8")
    if len(raw) > settings.max_file_write_bytes:
        raise HTTPException(status_code=413, detail="File content is too large")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw)
    after_sha256 = hashlib.sha256(raw).hexdigest()
    structured = {
        "path": relative_path,
        "operation": "write",
        "bytes": len(raw),
        "bytes_before": len(before_raw),
        "bytes_after": len(raw),
        "replacements": 0,
        "before_sha256": before_sha256,
        "after_sha256": after_sha256,
        "diff": {
            "format": "unified",
            "suppressed": True,
            "reason": "server write diff is not materialized",
            "truncated": False,
            "added_lines": 0,
            "removed_lines": 0,
            "hunks": [],
        },
    }
    file_change = ports.persist_file_change(
        db,
        user=user,
        origin="server",
        resource_id=None,
        tool_call_id=context.tool_call_id,
        structured=structured,
        lease_context=lease_context,
        chat_context_id=context.chat_context_id,
    )
    return ports.wrap_result(
        {
            "path": relative_path,
            "bytes": len(raw),
            "before_sha256": before_sha256,
            "after_sha256": after_sha256,
            "file_change_id": file_change.id,
        }
    )


async def dispatch_thin_client_file_write(
    args: dict[str, Any],
    context: McpExecutionContext,
    ports: FileWriteToolPorts,
) -> dict[str, Any]:
    user = context.user
    db = context.db
    settings = context.settings
    client = db.get(ThinClient, str(args.get("client_id", "")))
    if client is None or client.owner_subject != user.subject:
        raise HTTPException(status_code=404, detail="Thin client not found")

    lease_context = agent_coordination_service.validate_write_context(
        db,
        owner_subject=user.subject,
        origin="thin_client",
        resource_id=client.id,
        path=str(args.get("path", "")),
        data=args,
    )
    if lease_context:
        if not settings.gateway_agent_allow_unverified_git_context:
            git_response = await thin_client_manager.request(
                client.id,
                tool="git_state",
                arguments={
                    "worktree_path": lease_context.worktree_path,
                    "base_commit": lease_context.base_commit,
                },
                timeout_seconds=ports.bounded_timeout(
                    args.get("timeout_seconds"), settings
                ),
            )
            if not git_response.get("ok") or not isinstance(
                git_response.get("result"), dict
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Thin client does not support guarded Git worktree checks",
                )
            git_state = dict(git_response["result"])
            if str(git_state.get("toplevel") or "") != lease_context.worktree_path:
                raise HTTPException(
                    status_code=409,
                    detail="Thin-client lease path is not the Git worktree root",
                )
            ports.validate_git_state(git_state, lease_context)
        state_response = await thin_client_manager.request(
            client.id,
            tool="file_state",
            arguments={"path": args.get("path", "")},
            timeout_seconds=ports.bounded_timeout(
                args.get("timeout_seconds"), settings
            ),
        )
        if not state_response.get("ok") or not isinstance(
            state_response.get("result"), dict
        ):
            raise HTTPException(
                status_code=409,
                detail="Thin client does not support guarded file state checks",
            )
        state = dict(state_response["result"])
        if lease_context.expected_absent and bool(state.get("exists")):
            raise HTTPException(
                status_code=409, detail="File precondition failed: path already exists"
            )
        if (
            lease_context.expected_sha256
            and str(state.get("sha256") or "") != lease_context.expected_sha256
        ):
            raise HTTPException(
                status_code=409, detail="File precondition failed: sha256 mismatch"
            )

    arguments = {
        key: value
        for key, value in args.items()
        if key
        not in {
            "client_id",
            "room_id",
            "agent_id",
            "lease_id",
            "fencing_token",
            "base_commit",
            "branch_name",
            "worktree_path",
        }
    }
    authorized_v1 = bool(
        lease_context
        and thin_client_manager.supports_remote_write_authorization(client.id)
    )
    authorization_context = (
        {
            "path": str(args.get("path", "")),
            "lease_data": {
                key: args[key]
                for key in (
                    "room_id",
                    "agent_id",
                    "lease_id",
                    "fencing_token",
                    "base_commit",
                    "branch_name",
                    "worktree_path",
                    "expected_sha256",
                    "expected_absent",
                )
                if key in args
            },
            "lease_context": lease_context,
        }
        if authorized_v1
        else None
    )
    request_kwargs: dict[str, Any] = {}
    if authorization_context is not None:
        request_kwargs["authorization_context"] = authorization_context
    intent_request_id: str | None = None

    def persist_prepared_intent(
        request_id: str, connection_instance_id: str, arguments_sha256: str
    ) -> None:
        nonlocal intent_request_id
        if lease_context is None:
            raise HTTPException(status_code=409, detail="Guarded write context is missing")
        prepare_intent(
            db,
            owner_subject=user.subject,
            client_id=client.id,
            connection_instance_id=connection_instance_id,
            request_id=request_id,
            lease_id=lease_context.lease_id,
            fencing_token=lease_context.fencing_token,
            path=str(args.get("path", "")),
            arguments_sha256=arguments_sha256,
            expected_sha256=lease_context.expected_sha256,
            expected_absent=lease_context.expected_absent,
        )
        intent_request_id = request_id

    if authorized_v1:
        request_kwargs["prepare_write_intent"] = persist_prepared_intent
    try:
        response = await thin_client_manager.request(
            client.id,
            tool="write_file_v1" if authorized_v1 else "write_file",
            arguments=arguments,
            timeout_seconds=ports.bounded_timeout(args.get("timeout_seconds"), settings),
            **request_kwargs,
        )
    except BaseException:
        if intent_request_id is not None:
            db.rollback()
            mark_unknown(
                db, owner_subject=user.subject, request_id=intent_request_id,
                reason_code="connection_lost",
            )
        raise
    fence = response.get("_gateway_write_fence")
    confirmed = False
    try:
        if authorized_v1 and intent_request_id is None:
            raise HTTPException(status_code=409, detail="Durable remote write intent is missing")
        if not response.get("ok"):
            if intent_request_id is not None:
                mark_unknown(
                    db, owner_subject=user.subject, request_id=intent_request_id,
                    reason_code="write_result_missing",
                )
            return ports.wrap_result(
                {
                    "client_id": client.id,
                    "error": str(response.get("error") or "Thin client tool failed"),
                },
                is_error=True,
            )

        result = response.get("result")
        if not isinstance(result, dict):
            result = {"output": str(result)}
        structured = {
            "client_id": client.id,
            "path": str(result.get("path", args.get("path", ""))),
            "operation": str(result.get("operation", args.get("operation", "write"))),
            "bytes": int(result.get("bytes", 0)),
            "bytes_before": int(result.get("bytes_before", 0)),
            "bytes_after": int(result.get("bytes_after", result.get("bytes", 0))),
            "encoding": result.get("encoding"),
            "replacements": int(result.get("replacements", 0)),
            "content": result.get("content"),
            "before_sha256": result.get("before_sha256"),
            "after_sha256": result.get("after_sha256"),
            "diff": result.get("diff")
            or {
                "format": "unified",
                "suppressed": True,
                "reason": "not provided by thin client",
                "truncated": False,
                "added_lines": 0,
                "removed_lines": 0,
                "hunks": [],
            },
        }
        if lease_context and (
            (not structured.get("before_sha256") and not lease_context.expected_absent)
            or not structured.get("after_sha256")
        ):
            raise HTTPException(
                status_code=409, detail="Thin client did not return guarded write hashes"
            )
        if lease_context:
            received_before = structured.get("before_sha256")
            if (
                lease_context.expected_sha256
                and received_before != lease_context.expected_sha256
            ) or (lease_context.expected_absent and received_before is not None):
                raise HTTPException(
                    status_code=409,
                    detail="Thin client write receipt contradicts file precondition",
                )

        if lease_context and not authorized_v1:
            db.expire_all()
            try:
                refreshed_lease = agent_coordination_service.validate_write_context(
                    db,
                    owner_subject=user.subject,
                    origin="thin_client",
                    resource_id=client.id,
                    path=str(args.get("path", "")),
                    data=args,
                    lock_lease=True,
                )
            except HTTPException as exc:
                raise HTTPException(
                    status_code=409,
                    detail="Remote write outcome unknown: lease changed during dispatch",
                ) from exc
            if refreshed_lease != lease_context:
                raise HTTPException(
                    status_code=409,
                    detail="Remote write outcome unknown: lease changed during dispatch",
                )

        if authorized_v1 and (fence is None or not fence.is_active()):
            raise HTTPException(
                status_code=409,
                detail="Remote write outcome unknown: lease fence expired",
            )

        persistence_options: dict[str, bool] = {"commit": False} if authorized_v1 else {}
        file_change = ports.persist_file_change(
            db,
            user=user,
            origin="thin_client",
            resource_id=client.id,
            tool_call_id=context.tool_call_id,
            structured=structured,
            lease_context=lease_context,
            chat_context_id=context.chat_context_id,
            **persistence_options,
        )
        if intent_request_id is not None:
            confirm_intent(
                db,
                owner_subject=user.subject,
                request_id=intent_request_id,
                after_sha256=str(structured["after_sha256"]),
                file_change_id=file_change.id,
                verified_receipt=True,
            )
            confirmed = True
        structured["file_change_id"] = file_change.id
        return ports.wrap_result(structured)
    except BaseException:
        if intent_request_id is not None and not confirmed:
            db.rollback()
            mark_unknown(
                db, owner_subject=user.subject, request_id=intent_request_id,
                reason_code="write_result_missing",
            )
        raise
    finally:
        if fence is not None:
            fence.release()
