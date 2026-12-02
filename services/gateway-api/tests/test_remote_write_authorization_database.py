from __future__ import annotations

from pathlib import Path

import pytest
from gateway_api.agent_coordination import agent_coordination_service
from gateway_api.database import Base
from gateway_api.models import AgentInstance, CollaborationRoom, ThinClient
from gateway_api.routers import thin_clients
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from test_agent_lease_db_integration import _acquire, _guard


@pytest.fixture()
def remote_sqlite_lease_engine(tmp_path: Path):
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'remote-v1-lease.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(
            CollaborationRoom(
                id="room-a",
                owner_subject="tenant-a",
                title="Remote authorization v1",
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
        db.commit()
    yield engine
    engine.dispose()


def test_pre_mutation_grant_checks_fresh_database_lease_and_owner(
    remote_sqlite_lease_engine: Engine, monkeypatch
) -> None:
    with Session(remote_sqlite_lease_engine) as db:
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
        lease = _acquire(db, "agent-a")
        lease.origin = "thin_client"
        lease.resource_id = "client-a"
        lease_id = lease.id
        fencing_token = lease.fencing_token
        guard = _guard(lease)
        db.commit()

    with Session(remote_sqlite_lease_engine) as db:
        expected = agent_coordination_service.validate_write_context(
            db,
            owner_subject="tenant-a",
            origin="thin_client",
            resource_id="client-a",
            path="worktrees/shared/src/guarded.txt",
            data=guard,
            lock_lease=True,
        )
    assert expected is not None
    context = {
        "path": "worktrees/shared/src/guarded.txt",
        "lease_data": guard,
        "lease_context": expected,
    }
    monkeypatch.setattr(
        thin_clients, "SessionLocal", lambda: Session(remote_sqlite_lease_engine)
    )

    assert thin_clients._authorize_remote_write_request(
        "client-a", "tenant-a", context
    )
    assert not thin_clients._authorize_remote_write_request(
        "client-a", "another-tenant", context
    )
    assert not thin_clients._authorize_remote_write_request(
        "client-a", "tenant-a", {**context, "path": "worktrees/shared/src/other.txt"}
    )
    with Session(remote_sqlite_lease_engine) as db:
        agent_coordination_service.release_lease(
            db,
            owner_subject="tenant-a",
            lease_id=lease_id,
            actor_agent_id="agent-a",
            fencing_token=fencing_token,
        )
    assert not thin_clients._authorize_remote_write_request(
        "client-a", "tenant-a", context
    )
