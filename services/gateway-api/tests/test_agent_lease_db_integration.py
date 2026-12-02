from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException
from gateway_api.agent_coordination import agent_coordination_service
from gateway_api.database import Base
from gateway_api.models import AgentInstance, CollaborationRoom, ResourceLease
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session


@pytest.fixture()
def lease_engine(tmp_path: Path):
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'fencing.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(
            CollaborationRoom(
                id="room-a",
                owner_subject="tenant-a",
                title="Isolated fencing integration",
                status="active",
                policy={},
            )
        )
        for suffix in ("a", "b"):
            db.add(
                AgentInstance(
                    id=f"agent-{suffix}",
                    owner_subject="tenant-a",
                    logical_agent_id=f"agent-{suffix}",
                    instance_id=f"instance-{suffix}",
                    display_name=f"Agent {suffix}",
                    current_room_id="room-a",
                    status="active",
                    capabilities=[],
                    labels={},
                )
            )
        db.commit()
    yield engine
    engine.dispose()


def _acquire(db: Session, holder: str) -> ResourceLease:
    return agent_coordination_service.acquire_lease(
        db,
        owner_subject="tenant-a",
        data={
            "room_id": "room-a",
            "holder_agent_id": holder,
            "origin": "server",
            "mode": "exclusive_write",
            "reservations": [
                {"kind": "path", "pattern": "src/guarded.txt", "recursive": False}
            ],
            "branch_name": f"feature/{holder}",
            "worktree_path": "worktrees/shared",
            "base_commit": "a" * 40,
            "expected_head": "a" * 40,
        },
    )


def _guard(lease: ResourceLease, *, holder: str | None = None) -> dict:
    return {
        "lease_id": lease.id,
        "room_id": lease.room_id,
        "agent_id": holder or lease.holder_agent_id,
        "fencing_token": lease.fencing_token,
        "branch_name": lease.branch_name,
        "worktree_path": lease.worktree_path,
        "base_commit": lease.base_commit,
        "expected_absent": True,
    }


def _validate(db: Session, *, data: dict, owner: str = "tenant-a"):
    return agent_coordination_service.validate_write_context(
        db,
        owner_subject=owner,
        origin="server",
        resource_id=None,
        path="worktrees/shared/src/guarded.txt",
        data=data,
    )


def test_real_db_release_reacquire_rejects_old_and_foreign_guards(
    lease_engine: Engine,
) -> None:
    with Session(lease_engine) as db:
        original = _acquire(db, "agent-a")
        original_id = original.id
        old_guard = _guard(original)
        assert original.fencing_token == 1

    with Session(lease_engine) as db:
        admitted = _validate(db, data=old_guard)
        assert admitted is not None and admitted.lease_id == original_id
        for bad in (
            {**old_guard, "agent_id": "agent-b"},
            {**old_guard, "room_id": "room-b"},
            {**old_guard, "fencing_token": 0},
            {**old_guard, "fencing_token": -1},
            {**old_guard, "fencing_token": True},
        ):
            with pytest.raises(HTTPException) as raised:
                _validate(db, data=bad)
            assert raised.value.status_code in (400, 409)
        with pytest.raises(HTTPException) as cross_tenant:
            _validate(db, data=old_guard, owner="tenant-b")
        assert cross_tenant.value.status_code == 409

    with Session(lease_engine) as db:
        released = agent_coordination_service.release_lease(
            db,
            owner_subject="tenant-a",
            lease_id=original_id,
            actor_agent_id="agent-a",
            fencing_token=1,
        )
        assert released.status == "released"

    with Session(lease_engine) as db:
        with pytest.raises(HTTPException) as rejected:
            _validate(db, data=old_guard)
        assert rejected.value.status_code == 409

        new_lease = _acquire(db, "agent-b")
        assert new_lease.fencing_token == 2
        new_guard = _guard(new_lease)

    with Session(lease_engine) as db:
        with pytest.raises(HTTPException) as stale:
            _validate(db, data=old_guard)
        assert stale.value.status_code == 409
        accepted = _validate(db, data=new_guard)
        assert accepted is not None
        assert accepted.fencing_token == 2
        assert accepted.agent_id == "agent-b"

        stored = (
            db.query(ResourceLease)
            .filter(ResourceLease.owner_subject == "tenant-a")
            .order_by(ResourceLease.fencing_token)
            .all()
        )
        assert [(item.fencing_token, item.status) for item in stored] == [
            (1, "released"),
            (2, "active"),
        ]


def test_real_db_expiry_invalidates_leases_and_blocks_stale_guard(
    lease_engine: Engine,
) -> None:
    with Session(lease_engine) as db:
        lease = _acquire(db, "agent-a")
        lease_id = lease.id
        guard = _guard(lease)
        lease.expires_at = datetime.now(UTC) - timedelta(seconds=10)
        db.commit()

    with Session(lease_engine) as db:
        with pytest.raises(HTTPException) as expired:
            _validate(db, data=guard)
        assert expired.value.status_code == 409
        db.expire_all()
        persisted = db.get(ResourceLease, lease_id)
        assert persisted is not None
        assert persisted.status == "expired"


def test_real_db_two_sessions_revalidate_against_released_lease(
    lease_engine: Engine,
) -> None:
    with Session(lease_engine) as db:
        lease = _acquire(db, "agent-a")
        guard = _guard(lease)
        lease_id = lease.id

    with Session(lease_engine) as first, Session(lease_engine) as second:
        assert _validate(first, data=guard) is not None
        agent_coordination_service.release_lease(
            second,
            owner_subject="tenant-a",
            lease_id=lease_id,
            actor_agent_id="agent-a",
            fencing_token=1,
        )
        with pytest.raises(HTTPException) as stale:
            _validate(first, data=guard)
        assert stale.value.status_code == 409


def test_real_db_foreign_release_and_stale_renew_preserve_lease_state(
    lease_engine: Engine,
) -> None:
    with Session(lease_engine) as db:
        lease = _acquire(db, "agent-a")
        lease_id = lease.id

    with Session(lease_engine) as db:
        with pytest.raises(HTTPException) as foreign:
            agent_coordination_service.release_lease(
                db,
                owner_subject="tenant-a",
                lease_id=lease_id,
                actor_agent_id="agent-b",
                fencing_token=1,
            )
        assert foreign.value.status_code == 403
        assert db.get(ResourceLease, lease_id).status == "active"

        with pytest.raises(HTTPException) as stale:
            agent_coordination_service.renew_lease(
                db,
                owner_subject="tenant-a",
                lease_id=lease_id,
                holder_agent_id="agent-a",
                fencing_token=0,
                ttl_seconds=300,
            )
        assert stale.value.status_code == 400

        with pytest.raises(HTTPException) as foreign_owner:
            agent_coordination_service.release_lease(
                db,
                owner_subject="tenant-b",
                lease_id=lease_id,
                actor_agent_id="agent-a",
                fencing_token=1,
            )
        assert foreign_owner.value.status_code == 404

        agent_coordination_service.release_lease(
            db,
            owner_subject="tenant-a",
            lease_id=lease_id,
            actor_agent_id="agent-a",
            fencing_token=1,
        )
        with pytest.raises(HTTPException) as no_renew:
            agent_coordination_service.renew_lease(
                db,
                owner_subject="tenant-a",
                lease_id=lease_id,
                holder_agent_id="agent-a",
                fencing_token=1,
                ttl_seconds=300,
            )
        assert no_renew.value.status_code == 409


def test_real_db_handoff_checks_source_fence_and_active_status(
    lease_engine: Engine,
) -> None:
    with Session(lease_engine) as db:
        lease = _acquire(db, "agent-a")
        lease_id = lease.id

    handoff_data = {
        "room_id": "room-a",
        "source_agent_id": "agent-a",
        "target_agent_id": "agent-b",
        "lease_id": lease_id,
        "expected_fencing_token": 0,
        "required_change_ids": [],
    }

    with Session(lease_engine) as db:
        with pytest.raises(HTTPException) as invalid:
            agent_coordination_service.create_handoff(
                db,
                owner_subject="tenant-a",
                data=handoff_data,
            )
        assert invalid.value.status_code == 400

        handoff = agent_coordination_service.create_handoff(
            db,
            owner_subject="tenant-a",
            data={**handoff_data, "expected_fencing_token": 1},
        )
        assert handoff.expected_fencing_token == 1
        assert handoff.lease_id == lease_id

    with Session(lease_engine) as db:
        agent_coordination_service.release_lease(
            db,
            owner_subject="tenant-a",
            lease_id=lease_id,
            actor_agent_id="agent-a",
            fencing_token=1,
        )

    with Session(lease_engine) as db:
        with pytest.raises(HTTPException) as revoked:
            agent_coordination_service.create_handoff(
                db,
                owner_subject="tenant-a",
                data={**handoff_data, "expected_fencing_token": 1},
            )
        assert revoked.value.status_code == 409


@pytest.mark.parametrize(
    ("actor_id", "fencing_token", "status_code"),
    [
        ("agent-b", 1, 403),
        ("agent-a", 0, 400),
        ("agent-a", 2, 409),
        ("agent-b", 0, 400),
    ],
)
def test_released_lease_rejects_foreign_actor_and_stale_fence(
    lease_engine: Engine,
    actor_id: str,
    fencing_token: int,
    status_code: int,
) -> None:
    with Session(lease_engine) as db:
        lease = _acquire(db, "agent-a")
        lease_id = lease.id
        released = agent_coordination_service.release_lease(
            db,
            owner_subject="tenant-a",
            lease_id=lease_id,
            actor_agent_id="agent-a",
            fencing_token=1,
        )
        assert released.status == "released"

    with Session(lease_engine) as db:
        with pytest.raises(HTTPException) as rejected:
            agent_coordination_service.release_lease(
                db,
                owner_subject="tenant-a",
                lease_id=lease_id,
                actor_agent_id=actor_id,
                fencing_token=fencing_token,
            )
        assert rejected.value.status_code == status_code
        db.expire_all()
        assert db.get(ResourceLease, lease_id).status == "released"


def test_released_lease_idempotency_preserved_for_original_holder(
    lease_engine: Engine,
) -> None:
    with Session(lease_engine) as db:
        lease = _acquire(db, "agent-a")
        lease_id = lease.id
        first = agent_coordination_service.release_lease(
            db,
            owner_subject="tenant-a",
            lease_id=lease_id,
            actor_agent_id="agent-a",
            fencing_token=lease.fencing_token,
        )
        again = agent_coordination_service.release_lease(
            db,
            owner_subject="tenant-a",
            lease_id=lease_id,
            actor_agent_id="agent-a",
            fencing_token=lease.fencing_token,
        )
        assert again.id == first.id
        assert again.status == "released"


@pytest.mark.parametrize("fencing_token", [True, 1.0])
def test_real_db_release_rejects_coercible_noninteger_token(
    lease_engine: Engine, fencing_token: object
) -> None:
    with Session(lease_engine) as db:
        lease = _acquire(db, "agent-a")
        lease_id = lease.id

    with Session(lease_engine) as db:
        with pytest.raises(HTTPException) as rejected:
            agent_coordination_service.release_lease(
                db,
                owner_subject="tenant-a",
                lease_id=lease_id,
                actor_agent_id="agent-a",
                fencing_token=fencing_token,
            )
        assert rejected.value.status_code == 400
        db.expire_all()
        assert db.get(ResourceLease, lease_id).status == "active"


@pytest.mark.parametrize("fencing_token", [True, 1.0])
def test_real_db_renew_rejects_coercible_noninteger_token(
    lease_engine: Engine, fencing_token: object
) -> None:
    with Session(lease_engine) as db:
        lease = _acquire(db, "agent-a")
        lease_id = lease.id

    with Session(lease_engine) as db:
        with pytest.raises(HTTPException) as rejected:
            agent_coordination_service.renew_lease(
                db,
                owner_subject="tenant-a",
                lease_id=lease_id,
                holder_agent_id="agent-a",
                fencing_token=fencing_token,
                ttl_seconds=300,
            )
        assert rejected.value.status_code == 400
        db.expire_all()
        assert db.get(ResourceLease, lease_id).status == "active"
