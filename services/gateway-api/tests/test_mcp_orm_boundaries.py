from __future__ import annotations

import inspect
from datetime import UTC
from uuid import uuid4

from gateway_api import models, models_mcp, models_shared
from gateway_api.database import Base
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session


def mcp_classes() -> dict[str, type]:
    return {
        name: value
        for name, value in vars(models_mcp).items()
        if name.startswith("Mcp")
        and inspect.isclass(value)
        and issubclass(value, Base)
        and value.__module__ == models_mcp.__name__
    }


def test_all_mcp_models_remain_original_import_aliases() -> None:
    classes = mcp_classes()
    assert len(classes) == 26
    for name, cls in classes.items():
        assert getattr(models, name) is cls
        assert cls.__table__ is Base.metadata.tables[cls.__tablename__]


def test_single_declarative_registry_and_shared_utc_clock() -> None:
    assert models.User.__table__ is Base.metadata.tables["users"]
    assert models.OutboxEvent.__table__ is Base.metadata.tables["outbox_events"]
    assert models.LupTaskStart.__table__ is Base.metadata.tables["lup_task_starts"]
    assert models.utcnow is models_shared.utcnow
    assert models_mcp.utcnow is models_shared.utcnow
    assert models.utcnow().tzinfo is UTC


def test_mcp_table_identity_and_foreign_keys_are_registered() -> None:
    mcp_tables = {cls.__tablename__: cls.__table__ for cls in mcp_classes().values()}
    assert len(mcp_tables) == 26
    assert len(Base.metadata.tables) == 74
    assert models.RemoteWriteIntent.__table__ is Base.metadata.tables["remote_write_intents"]
    assert all(
        Base.metadata.tables[name] is table for name, table in mcp_tables.items()
    )
    for table in mcp_tables.values():
        for foreign_key in table.foreign_keys:
            assert (
                foreign_key.column.table
                is Base.metadata.tables[foreign_key.column.table.name]
            )


def test_invocation_revision_and_owner_columns_keep_persistence_contract() -> None:
    invocation = models.McpInvocation.__table__
    assert {
        "owner_subject",
        "actor_subject",
        "server_id",
        "tool_id",
        "revision_id",
        "arguments_sha256",
        "idempotency_key",
        "normalized_error_code",
        "unknown_outcome",
        "response_sha256",
        "started_at",
        "completed_at",
    }.issubset(invocation.columns.keys())
    references = {fk.target_fullname for fk in invocation.foreign_keys}
    assert "mcp_servers.id" in references
    assert "mcp_tools.id" in references
    assert "mcp_tool_revisions.id" in references


def test_sqlite_create_all_and_commit_rollback_preserve_mcp_persistence() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    committed_id = str(uuid4())
    rolled_back_id = str(uuid4())
    with Session(engine) as session:
        session.add(
            models.McpCredentialBinding(
                id=committed_id,
                owner_subject="owner-1",
                binding_type="service_account",
            )
        )
        session.commit()
        session.add(
            models.McpCredentialBinding(
                id=rolled_back_id,
                owner_subject="owner-1",
                binding_type="service_account",
            )
        )
        session.flush()
        session.rollback()

    with Session(engine) as session:
        saved = session.scalar(
            select(models.McpCredentialBinding).where(
                models.McpCredentialBinding.id == committed_id
            )
        )
        missing = session.scalar(
            select(models.McpCredentialBinding).where(
                models.McpCredentialBinding.id == rolled_back_id
            )
        )
        assert saved is not None
        assert saved.owner_subject == "owner-1"
        assert saved.binding_type == "service_account"
        assert missing is None
    engine.dispose()
