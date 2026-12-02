from __future__ import annotations

import re
import uuid
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .agent_coordination import normalize_relative_path
from .models import RemoteWriteIntent, utcnow

_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_UNKNOWN_REASONS = frozenset(
    {
        "authorization_lost",
        "connection_lost",
        "gateway_restart",
        "stale_after_restart",
        "timeout",
        "write_result_missing",
    }
)


def _required(value: str, *, field: str, maximum: int) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise HTTPException(status_code=400, detail=f"Invalid {field}")
    return value


def _digest(value: str | None, *, field: str, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or _SHA256_PATTERN.fullmatch(value) is None:
        raise HTTPException(status_code=400, detail=f"Invalid {field}")
    return value


def _intent(db: Session, *, owner_subject: str, request_id: str) -> RemoteWriteIntent:
    record = db.scalar(
        select(RemoteWriteIntent)
        .where(
            RemoteWriteIntent.owner_subject == owner_subject,
            RemoteWriteIntent.request_id == request_id,
        )
        .with_for_update()
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Remote write intent not found")
    return record


def prepare_intent(
    db: Session,
    *,
    owner_subject: str,
    client_id: str,
    connection_instance_id: str,
    request_id: str,
    lease_id: str,
    fencing_token: int,
    path: str,
    arguments_sha256: str,
    expected_sha256: str | None,
    expected_absent: bool,
) -> RemoteWriteIntent:
    owner_subject = _required(owner_subject, field="owner_subject", maximum=255)
    client_id = _required(client_id, field="client_id", maximum=160)
    connection_instance_id = _required(
        connection_instance_id, field="connection_instance_id", maximum=64
    )
    request_id = _required(request_id, field="request_id", maximum=36)
    lease_id = _required(lease_id, field="lease_id", maximum=36)
    arguments_sha256 = _digest(arguments_sha256, field="arguments_sha256")
    expected_sha256 = _digest(
        expected_sha256, field="expected_sha256", optional=True
    )
    if (
        isinstance(fencing_token, bool)
        or not isinstance(fencing_token, int)
        or not 1 <= fencing_token <= 2**63 - 1
        or not isinstance(expected_absent, bool)
        or expected_absent == (expected_sha256 is not None)
    ):
        raise HTTPException(status_code=400, detail="Invalid remote write precondition")
    normalized_path = normalize_relative_path(path)
    if normalized_path == ".":
        raise HTTPException(status_code=400, detail="Remote write path is required")
    existing = db.scalar(
        select(RemoteWriteIntent.id).where(
            RemoteWriteIntent.owner_subject == owner_subject,
            RemoteWriteIntent.request_id == request_id,
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail="Remote write request already recorded; reconcile before retry",
        )
    record = RemoteWriteIntent(
        id=str(uuid.uuid4()),
        owner_subject=owner_subject,
        client_id=client_id,
        connection_instance_id=connection_instance_id,
        request_id=request_id,
        lease_id=lease_id,
        fencing_token=fencing_token,
        path=normalized_path,
        arguments_sha256=arguments_sha256,
        expected_sha256=expected_sha256,
        expected_absent=expected_absent,
        status="prepared",
    )
    db.add(record)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Remote write request already recorded; reconcile before retry",
        ) from exc
    return record


def mark_authorized(
    db: Session, *, owner_subject: str, request_id: str
) -> RemoteWriteIntent:
    record = _intent(db, owner_subject=owner_subject, request_id=request_id)
    if record.status != "prepared":
        raise HTTPException(status_code=409, detail="Remote write intent is not prepared")
    record.status = "authorized"
    record.updated_at = utcnow()
    db.commit()
    return record


def mark_unknown(
    db: Session, *, owner_subject: str, request_id: str, reason_code: str
) -> RemoteWriteIntent:
    if reason_code not in _UNKNOWN_REASONS:
        raise HTTPException(status_code=400, detail="Invalid outcome reason")
    record = _intent(db, owner_subject=owner_subject, request_id=request_id)
    if record.status == "confirmed":
        raise HTTPException(status_code=409, detail="Remote write already confirmed")
    if record.status != "unknown_outcome":
        record.status = "unknown_outcome"
        record.reason_code = reason_code
        record.updated_at = utcnow()
        db.commit()
    return record


def confirm_intent(
    db: Session,
    *,
    owner_subject: str,
    request_id: str,
    after_sha256: str,
    file_change_id: str,
    verified_receipt: bool = False,
) -> RemoteWriteIntent:
    if verified_receipt is not True:
        raise HTTPException(status_code=409, detail="Verified write receipt required")
    after_sha256 = _digest(after_sha256, field="after_sha256")
    file_change_id = _required(file_change_id, field="file_change_id", maximum=36)
    record = _intent(db, owner_subject=owner_subject, request_id=request_id)
    if record.status != "authorized":
        raise HTTPException(status_code=409, detail="Remote write cannot be confirmed")
    record.status = "confirmed"
    record.after_sha256 = after_sha256
    record.file_change_id = file_change_id
    record.updated_at = utcnow()
    record.settled_at = record.updated_at
    db.commit()
    return record


def recover_unsettled(db: Session, *, older_than: datetime) -> int:
    if older_than.tzinfo is None:
        raise HTTPException(status_code=400, detail="Recovery cutoff must include timezone")
    records = db.scalars(
        select(RemoteWriteIntent)
        .where(
            RemoteWriteIntent.status.in_(("prepared", "authorized")),
            RemoteWriteIntent.updated_at < older_than,
        )
        .with_for_update(skip_locked=True)
    ).all()
    for record in records:
        record.status = "unknown_outcome"
        record.reason_code = "stale_after_restart"
        record.updated_at = utcnow()
    db.commit()
    return len(records)


def classify_observed_file(
    record: RemoteWriteIntent, observed: dict[str, object]
) -> str:
    if record.status != "unknown_outcome":
        return "not_a_reconciliation_candidate"
    if not isinstance(observed, dict) or not isinstance(observed.get("exists"), bool):
        return "insufficient_evidence"
    exists = observed["exists"]
    if record.expected_absent:
        return "diverged_unknown" if exists else "unchanged_at_observation"
    sha256 = observed.get("sha256")
    if exists and sha256 == record.expected_sha256:
        return "unchanged_at_observation"
    return "diverged_unknown"
