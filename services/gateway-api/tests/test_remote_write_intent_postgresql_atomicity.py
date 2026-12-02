from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from gateway_api.models import FileChangeSet, RemoteWriteIntent
from gateway_api.remote_write_intents import (
    confirm_intent,
    mark_authorized,
    prepare_intent,
)
from gateway_api.routers import mcp
from sqlalchemy import select
from sqlalchemy.orm import Session

pytest_plugins = ["test_remote_write_postgresql_fence"]


def test_postgresql_v1_provenance_commits_with_intent(
    postgres_fence_engine, monkeypatch
) -> None:
    monkeypatch.setattr(mcp, "emit_event", MagicMock())
    with Session(postgres_fence_engine) as db:
        prepare_intent(
            db,
            owner_subject="tenant-a",
            client_id="client-a",
            connection_instance_id="connection-a",
            request_id="pg-atomic-1",
            lease_id="lease-a",
            fencing_token=7,
            path="guarded.txt",
            arguments_sha256="b" * 64,
            expected_sha256="a" * 64,
            expected_absent=False,
        )
        mark_authorized(db, owner_subject="tenant-a", request_id="pg-atomic-1")
        change = mcp._persist_file_change(
            db,
            user=SimpleNamespace(subject="tenant-a"),
            origin="thin_client",
            resource_id="client-a",
            tool_call_id="call-1",
            structured={
                "path": "guarded.txt",
                "operation": "write",
                "before_sha256": "a" * 64,
                "after_sha256": "c" * 64,
                "bytes": 6,
            },
            commit=False,
        )
        with Session(postgres_fence_engine) as observer:
            assert observer.get(FileChangeSet, change.id) is None
        confirm_intent(
            db,
            owner_subject="tenant-a",
            request_id="pg-atomic-1",
            after_sha256="c" * 64,
            file_change_id=change.id,
            verified_receipt=True,
        )
    with Session(postgres_fence_engine) as observer:
        stored = observer.scalar(select(RemoteWriteIntent))
        change = observer.scalar(select(FileChangeSet))
        assert stored.status == "confirmed"
        assert stored.file_change_id == change.id
