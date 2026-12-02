from __future__ import annotations

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from gateway_api.agent_coordination import agent_coordination_service
from gateway_api.database import Base
from gateway_api.models import AgentInstance, CollaborationRoom, ThinClient
from gateway_api.remote_write_lease_fence import BoundedWriteLeaseFence
from gateway_api.routers.thin_clients import _verify_remote_write_lease
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from test_agent_lease_db_integration import _acquire, _guard


@pytest.fixture()
def postgres_fence_engine() -> Iterator[Engine]:
    if os.environ.get("CMG_QUAL_POSTGRES_FENCE") != "1":
        pytest.skip("Isolated PostgreSQL fence test requires explicit opt-in")
    admin = create_engine("postgresql+psycopg://developer@/cmg_fence_4b2")
    schema = f"fence_{uuid4().hex}"
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        "postgresql+psycopg://developer@/cmg_fence_4b2",
        connect_args={"options": f"-csearch_path={schema}"},
    )
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            db.add(
                CollaborationRoom(
                    id="room-a",
                    owner_subject="tenant-a",
                    title="PostgreSQL remote write fence",
                    status="active",
                    policy={},
                )
            )
            db.flush()
            db.add(
                AgentInstance(
                    id="agent-a",
                    owner_subject="tenant-a",
                    logical_agent_id="agent-a",
                    instance_id="instance-a",
                    display_name="Agent A",
                    current_room_id="room-a",
                    status="active",
                    capabilities=[],
                    labels={},
                )
            )
            db.add(
                ThinClient(
                    id="client-a",
                    owner_subject="tenant-a",
                    hostname="test-client",
                    directory="workspace",
                    agent_token_hash="test-hash",
                    status="online",
                    meta={},
                )
            )
            db.commit()
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_postgresql_release_waits_for_remote_write_fence(
    postgres_fence_engine: Engine,
) -> None:
    engine = postgres_fence_engine
    with Session(engine) as db:
        lease = _acquire(db, "agent-a")
        lease.origin = "thin_client"
        lease.resource_id = "client-a"
        lease_id = lease.id
        fencing_token = lease.fencing_token
        guard = _guard(lease)
        db.commit()
        expected = agent_coordination_service.validate_write_context(
            db,
            owner_subject="tenant-a",
            origin="thin_client",
            resource_id="client-a",
            path="worktrees/shared/src/guarded.txt",
            data=guard,
            lock_lease=True,
        )
        db.rollback()

    assert expected is not None
    context = {
        "path": "worktrees/shared/src/guarded.txt",
        "lease_data": guard,
        "lease_context": expected,
    }
    fence = BoundedWriteLeaseFence()
    with ThreadPoolExecutor(max_workers=1) as executor:
        held = executor.submit(
            fence.hold,
            lambda: Session(engine),
            lambda db: _verify_remote_write_lease(
                db, "client-a", "tenant-a", context
            ),
            5.0,
        )
        assert fence.ready.wait(3.0)
        assert fence.is_active()
        with Session(engine) as competitor:
            competitor.execute(text("SET LOCAL lock_timeout = '250ms'"))
            with pytest.raises(OperationalError):
                agent_coordination_service.release_lease(
                    competitor,
                    owner_subject="tenant-a",
                    lease_id=lease_id,
                    actor_agent_id="agent-a",
                    fencing_token=fencing_token,
                )
            competitor.rollback()
        assert fence.is_active()
        fence.release()
        assert held.result(timeout=3.0) is True
    assert fence.finished.is_set()
    with Session(engine) as db:
        released = agent_coordination_service.release_lease(
            db,
            owner_subject="tenant-a",
            lease_id=lease_id,
            actor_agent_id="agent-a",
            fencing_token=fencing_token,
        )
    assert released.status == "released"
