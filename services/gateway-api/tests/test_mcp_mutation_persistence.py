from __future__ import annotations

import pytest
from fastapi import HTTPException
from gateway_api import mcp_federation, mcp_mutation_persistence
from gateway_api.database import Base
from gateway_api.mcp_federation_policy import sha256_json
from gateway_api.models import McpMutationReceipt
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session


def request() -> dict[str, object]:
    return {"policy_id": "policy-1", "expected_version": 0, "data": {"enabled": True}}


def save_receipt(
    db: Session,
    *,
    owner_subject: str = "tenant-a",
    idempotency_key: str = "policy-request-1",
) -> McpMutationReceipt:
    existing, digest = mcp_federation._mutation_receipt(
        db,
        owner_subject=owner_subject,
        operation="policy.upsert",
        idempotency_key=idempotency_key,
        request=request(),
    )
    assert existing is None
    return mcp_federation._record_mutation_receipt(
        db,
        owner_subject=owner_subject,
        operation="policy.upsert",
        idempotency_key=idempotency_key,
        request_hash=digest,
        resource_type="mcp_policy",
        resource_id="policy-1",
        response_version=1,
    )


def test_receipt_lookup_hash_matches_existing_policy_contract() -> None:
    expected = sha256_json({"operation": "policy.upsert", "request": request()})
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        receipt = save_receipt(db)
        assert receipt.request_hash == expected
        db.commit()
        existing, digest = mcp_federation._mutation_receipt(
            db,
            owner_subject="tenant-a",
            operation="policy.upsert",
            idempotency_key="policy-request-1",
            request=request(),
        )
        assert existing is not None
        assert existing.id == receipt.id
        assert digest == expected
    engine.dispose()


def test_receipt_conflict_is_rejected_with_original_http_status() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        save_receipt(db)
        db.commit()
        with pytest.raises(HTTPException) as raised:
            mcp_federation._mutation_receipt(
                db,
                owner_subject="tenant-a",
                operation="policy.upsert",
                idempotency_key="policy-request-1",
                request={"policy_id": "policy-2"},
            )
        assert raised.value.status_code == 409
        assert raised.value.detail == (
            "MCP mutation idempotency key was reused with a different request"
        )
    engine.dispose()


def test_receipts_are_scoped_to_owner_and_operation() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        save_receipt(db)
        db.commit()
        for owner, operation in (
            ("tenant-b", "policy.upsert"),
            ("tenant-a", "exposure.upsert"),
        ):
            existing, digest = mcp_federation._mutation_receipt(
                db,
                owner_subject=owner,
                operation=operation,
                idempotency_key="policy-request-1",
                request=request(),
            )
            assert existing is None
            assert digest == sha256_json({"operation": operation, "request": request()})
    engine.dispose()


def test_receipt_is_rolled_back_when_transaction_aborts() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        saved = save_receipt(db)
        receipt_id = saved.id
        db.flush()
        assert db.get(McpMutationReceipt, receipt_id) is saved
        db.rollback()
        assert db.get(McpMutationReceipt, receipt_id) is None
        assert db.scalars(select(McpMutationReceipt)).all() == []
    engine.dispose()


def test_persistence_adapter_preserves_legacy_receipt_type() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        receipt = save_receipt(db)
        assert type(receipt) is McpMutationReceipt
        assert receipt.resource_id == "policy-1"
        assert receipt.response_version == 1
        assert receipt.owner_subject == "tenant-a"
        assert receipt.created_at is not None
        db.commit()
        direct, digest = mcp_mutation_persistence.lookup_mutation_receipt(
            db,
            owner_subject="tenant-a",
            operation="policy.upsert",
            idempotency_key="policy-request-1",
            request=request(),
            conflict=mcp_federation._conflict,
        )
        assert direct is not None
        assert direct.id == receipt.id
        assert digest == receipt.request_hash
    engine.dispose()
