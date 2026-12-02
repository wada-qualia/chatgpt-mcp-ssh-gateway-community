from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from .mcp_federation_policy import sha256_json
from .models import McpMutationReceipt, utcnow


def lookup_mutation_receipt(
    db: Session,
    *,
    owner_subject: str,
    operation: str,
    idempotency_key: str,
    request: dict[str, Any],
    conflict: Callable[[str], HTTPException],
) -> tuple[McpMutationReceipt | None, str]:
    request_hash = sha256_json({"operation": operation, "request": request})
    receipt = (
        db.query(McpMutationReceipt)
        .filter(
            McpMutationReceipt.owner_subject == owner_subject,
            McpMutationReceipt.operation == operation,
            McpMutationReceipt.idempotency_key == idempotency_key,
        )
        .first()
    )
    if receipt is not None and receipt.request_hash != request_hash:
        raise conflict(
            "MCP mutation idempotency key was reused with a different request"
        )
    return receipt, request_hash


def record_mutation_receipt(
    db: Session,
    *,
    owner_subject: str,
    operation: str,
    idempotency_key: str,
    request_hash: str,
    resource_type: str,
    resource_id: str,
    response_version: int | None,
) -> McpMutationReceipt:
    receipt = McpMutationReceipt(
        id=str(uuid.uuid4()),
        owner_subject=owner_subject,
        operation=operation,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        resource_type=resource_type,
        resource_id=resource_id,
        response_version=response_version,
        created_at=utcnow(),
    )
    db.add(receipt)
    return receipt
