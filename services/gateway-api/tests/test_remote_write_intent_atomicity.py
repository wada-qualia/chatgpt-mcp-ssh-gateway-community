from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from gateway_api.database import Base
from gateway_api.models import FileChangeSet, RemoteWriteIntent
from gateway_api.remote_write_intents import (
    confirm_intent,
    mark_authorized,
    mark_unknown,
    prepare_intent,
)
from gateway_api.routers import mcp
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session


@pytest.fixture()
def engine(tmp_path):
    database = create_engine(f"sqlite+pysqlite:///{tmp_path / 'atomic-write.sqlite'}")
    Base.metadata.create_all(database)
    yield database
    database.dispose()


def prepare_authorized(db):
    prepare_intent(
        db,
        owner_subject="tenant-a",
        client_id="client-a",
        connection_instance_id="connection-a",
        request_id="request-atomic",
        lease_id="lease-a",
        fencing_token=7,
        path="guarded.txt",
        arguments_sha256="b" * 64,
        expected_sha256="a" * 64,
        expected_absent=False,
    )
    mark_authorized(db, owner_subject="tenant-a", request_id="request-atomic")


def persist_uncommitted(db, monkeypatch):
    monkeypatch.setattr(mcp, "emit_event", MagicMock())
    return mcp._persist_file_change(
        db,
        user=SimpleNamespace(subject="tenant-a"),
        origin="thin_client",
        resource_id="client-a",
        tool_call_id="call-a",
        structured={
            "path": "guarded.txt",
            "operation": "write",
            "before_sha256": "a" * 64,
            "after_sha256": "c" * 64,
            "bytes": 6,
        },
        commit=False,
    )


def test_provenance_is_committed_only_with_verified_intent(engine, monkeypatch):
    with Session(engine) as db:
        prepare_authorized(db)
        change = persist_uncommitted(db, monkeypatch)
        with Session(engine) as reader:
            assert reader.get(FileChangeSet, change.id) is None
        confirm_intent(
            db,
            owner_subject="tenant-a",
            request_id="request-atomic",
            after_sha256="c" * 64,
            file_change_id=change.id,
            verified_receipt=True,
        )
    with Session(engine) as db:
        intent = db.scalar(select(RemoteWriteIntent))
        change = db.scalar(select(FileChangeSet))
        assert intent.status == "confirmed"
        assert intent.file_change_id == change.id
        assert intent.after_sha256 == change.after_sha256


def test_missing_verified_receipt_rolls_back_provenance(engine, monkeypatch):
    with Session(engine) as db:
        prepare_authorized(db)
        persist_uncommitted(db, monkeypatch)
        with pytest.raises(HTTPException) as error:
            confirm_intent(
                db,
                owner_subject="tenant-a",
                request_id="request-atomic",
                after_sha256="c" * 64,
                file_change_id="change-a",
            )
        assert error.value.status_code == 409
        db.rollback()
        mark_unknown(
            db,
            owner_subject="tenant-a",
            request_id="request-atomic",
            reason_code="write_result_missing",
        )
    with Session(engine) as db:
        assert db.scalar(select(FileChangeSet)) is None
        assert db.scalar(select(RemoteWriteIntent)).status == "unknown_outcome"
