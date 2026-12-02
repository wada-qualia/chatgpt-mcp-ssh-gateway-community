from __future__ import annotations

import pytest
from alembic import command
from gateway_api.models import RemoteWriteIntent
from gateway_api.remote_write_intents import prepare_intent
from gateway_api.schema_migrations import HEAD_REVISION, alembic_config
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session


def test_remote_write_intent_expand_and_guarded_downgrade(tmp_path):
    database_url = f"sqlite+pysqlite:///{tmp_path / 'remote-intents-migration.sqlite'}"
    config = alembic_config(database_url)
    command.upgrade(config, HEAD_REVISION)

    engine = create_engine(database_url)
    assert inspect(engine).has_table("remote_write_intents")
    with Session(engine) as db:
        prepare_intent(
            db,
            owner_subject="tenant-a",
            client_id="client-a",
            connection_instance_id="connection-a",
            request_id="request-1",
            lease_id="lease-a",
            fencing_token=7,
            path="worktrees/shared/src/guarded.txt",
            arguments_sha256="b" * 64,
            expected_sha256=None,
            expected_absent=True,
        )
        record = db.scalar(select(RemoteWriteIntent))
        assert record is not None
        assert record.status == "prepared"

    with pytest.raises(RuntimeError, match="nonempty"):
        command.downgrade(config, "20261024_0025")
    with Session(engine) as db:
        assert db.scalar(select(RemoteWriteIntent)) is not None
        db.query(RemoteWriteIntent).delete()
        db.commit()

    command.downgrade(config, "20261024_0025")
    assert not inspect(engine).has_table("remote_write_intents")
    engine.dispose()
