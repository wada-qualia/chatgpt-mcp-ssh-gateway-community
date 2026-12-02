from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from gateway_api.database import Base
from gateway_api.models import RemoteWriteIntent
from gateway_api.remote_write_intents import (
    classify_observed_file,
    confirm_intent,
    mark_authorized,
    mark_unknown,
    prepare_intent,
    recover_unsettled,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session


@pytest.fixture()
def db_engine(tmp_path):
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'write-intents.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


def intent_data(request_id="request-1", owner="tenant-a", path="src/guarded.txt"):
    return {
        "owner_subject": owner,
        "client_id": "client-a",
        "connection_instance_id": "connection-a",
        "request_id": request_id,
        "lease_id": "lease-a",
        "fencing_token": 7,
        "path": path,
        "arguments_sha256": "b" * 64,
        "expected_sha256": "a" * 64,
        "expected_absent": False,
    }


def test_preparation_commits_before_dispatch_and_never_replays(db_engine):
    with Session(db_engine) as db:
        prepared = prepare_intent(db, **intent_data())
        assert prepared.status == "prepared"
        assert len(prepared.arguments_sha256) == 64
        with pytest.raises(HTTPException) as duplicate:
            prepare_intent(db, **intent_data())
        assert duplicate.value.status_code == 409
    with Session(db_engine) as db:
        records = db.scalars(select(RemoteWriteIntent)).all()
        assert len(records) == 1
        assert records[0].request_id == "request-1"


def test_cross_tenant_request_ids_are_independent_and_scoped(db_engine):
    with Session(db_engine) as db:
        prepare_intent(db, **intent_data(owner="tenant-a"))
        prepare_intent(db, **intent_data(owner="tenant-b"))
        assert db.scalar(select(RemoteWriteIntent).where(RemoteWriteIntent.owner_subject == "tenant-b")).status == "prepared"
        with pytest.raises(HTTPException) as missing:
            mark_authorized(db, owner_subject="another-tenant", request_id="request-1")
        assert missing.value.status_code == 404


def test_authorized_intent_can_confirm_only_once_with_receipt(db_engine):
    with Session(db_engine) as db:
        prepare_intent(db, **intent_data())
        assert mark_authorized(db, owner_subject="tenant-a", request_id="request-1").status == "authorized"
        record = confirm_intent(
            db,
            owner_subject="tenant-a",
            request_id="request-1",
            after_sha256="c" * 64,
            file_change_id="change-1",
            verified_receipt=True,
        )
        assert record.status == "confirmed"
        with pytest.raises(HTTPException) as replay:
            confirm_intent(
                db,
                owner_subject="tenant-a",
                request_id="request-1",
                after_sha256="c" * 64,
                file_change_id="change-1",
            verified_receipt=True,
            )
        assert replay.value.status_code == 409
    with Session(db_engine) as db:
        record = db.scalar(select(RemoteWriteIntent))
        assert record.status == "confirmed"
        assert record.after_sha256 == "c" * 64
        assert record.file_change_id == "change-1"


def test_crash_recovery_records_unknown_without_claiming_rollback(db_engine):
    with Session(db_engine) as db:
        prepare_intent(db, **intent_data())
        mark_authorized(db, owner_subject="tenant-a", request_id="request-1")
        intent = db.scalar(select(RemoteWriteIntent))
        intent.updated_at = datetime.now(UTC) - timedelta(minutes=4)
        db.commit()
    with Session(db_engine) as db:
        assert recover_unsettled(db, older_than=datetime.now(UTC) - timedelta(minutes=1)) == 1
    with Session(db_engine) as db:
        intent = db.scalar(select(RemoteWriteIntent))
        assert intent.status == "unknown_outcome"
        assert intent.reason_code == "stale_after_restart"
        assert classify_observed_file(intent, {"exists": True, "sha256": "a" * 64}) == "unchanged_at_observation"
        assert classify_observed_file(intent, {"exists": True, "sha256": "d" * 64}) == "diverged_unknown"
        assert classify_observed_file(intent, {"exists": False, "sha256": None}) == "diverged_unknown"
        with pytest.raises(HTTPException):
            confirm_intent(
                db,
                owner_subject="tenant-a",
                request_id="request-1",
                after_sha256="d" * 64,
                file_change_id="change-2",
                verified_receipt=True,
            )


def test_failed_authorization_is_never_confirmed(db_engine):
    with Session(db_engine) as db:
        prepare_intent(db, **intent_data(request_id="request-2"))
        mark_unknown(db, owner_subject="tenant-a", request_id="request-2", reason_code="authorization_lost")
        with pytest.raises(HTTPException):
            mark_authorized(db, owner_subject="tenant-a", request_id="request-2")
        intent = db.scalar(select(RemoteWriteIntent).where(RemoteWriteIntent.request_id == "request-2"))
        assert intent.status == "unknown_outcome"


def test_missing_precondition_and_invalid_digest_fail_closed(db_engine):
    with Session(db_engine) as db:
        with pytest.raises(HTTPException):
            prepare_intent(db, **{**intent_data(), "expected_sha256": None})
        with pytest.raises(HTTPException):
            prepare_intent(db, **{**intent_data(), "arguments_sha256": "unverified"})
        with pytest.raises(HTTPException):
            prepare_intent(db, **intent_data(path="../outside.txt"))
        assert db.scalar(select(RemoteWriteIntent)) is None
