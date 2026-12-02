from __future__ import annotations

import os
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi import HTTPException
from gateway_api.agent_coordination import agent_coordination_service
from gateway_api.database import Base
from gateway_api.models import AgentInstance, CollaborationRoom, ResourceLease
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

POSTGRES_URL = os.getenv("GATEWAY_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_URL, reason="GATEWAY_TEST_POSTGRES_URL is required"
)


@pytest.fixture()
def lease_pg_engine() -> Iterator[Engine]:
    assert POSTGRES_URL is not None
    base_url = make_url(POSTGRES_URL)
    database_name = f"gateway_fence_concurrent_{uuid.uuid4().hex}"
    admin = create_engine(
        base_url.set(database="postgres"),
        isolation_level="AUTOCOMMIT",
    )
    identifier = admin.dialect.identifier_preparer.quote(database_name)
    with admin.connect() as connection:
        connection.exec_driver_sql(f"CREATE DATABASE {identifier}")
    engine = create_engine(
        base_url.set(database=database_name),
        connect_args={"options": "-c lock_timeout=5000"},
    )
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            db.add(
                CollaborationRoom(
                    id="room-a",
                    owner_subject="tenant-a",
                    title="PostgreSQL lease concurrency",
                    status="active",
                    policy={},
                )
            )
            db.flush()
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
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :database_name AND pid <> pg_backend_pid()"
                ),
                {"database_name": database_name},
            )
            connection.exec_driver_sql(f"DROP DATABASE {identifier}")
        admin.dispose()


def _lease_request(holder: str, *, reservation: str) -> dict[str, Any]:
    return {
        "room_id": "room-a",
        "holder_agent_id": holder,
        "origin": "server",
        "mode": "exclusive_write",
        "reservations": [
            {"kind": "path", "pattern": reservation, "recursive": False}
        ],
        "branch_name": f"feature/{holder}",
        "worktree_path": f"worktrees/{holder}",
        "base_commit": "a" * 40,
        "expected_head": "a" * 40,
    }


@pytest.mark.parametrize("overlap", [True, False])
def test_postgresql_simultaneous_acquire_serializes_room_fencing(
    lease_pg_engine: Engine, overlap: bool
) -> None:
    barrier = threading.Barrier(2)

    def acquire(suffix: str) -> tuple[str, int]:
        reservation = (
            "src/shared.txt" if overlap else f"src/{suffix}.txt"
        )
        with Session(lease_pg_engine) as db:
            barrier.wait(timeout=8)
            try:
                lease = agent_coordination_service.acquire_lease(
                    db,
                    owner_subject="tenant-a",
                    data=_lease_request(
                        f"agent-{suffix}", reservation=reservation
                    ),
                )
                return "acquired", lease.fencing_token
            except HTTPException as error:
                db.rollback()
                return "rejected", error.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(acquire, suffix) for suffix in ("a", "b")]
        outcomes = [future.result(timeout=20) for future in futures]

    with Session(lease_pg_engine) as db:
        active = db.query(ResourceLease).filter_by(status="active").all()
        if overlap:
            assert sorted(result[0] for result in outcomes) == [
                "acquired",
                "rejected",
            ]
            assert next(value for kind, value in outcomes if kind == "rejected") == 409
            assert len(active) == 1
            assert [lease.fencing_token for lease in active] == [1]
        else:
            assert sorted(outcomes) == [("acquired", 1), ("acquired", 2)]
            assert sorted(lease.fencing_token for lease in active) == [1, 2]


def test_postgresql_simultaneous_renew_and_release_preserves_revocation(
    lease_pg_engine: Engine,
) -> None:
    with Session(lease_pg_engine) as db:
        initial = agent_coordination_service.acquire_lease(
            db,
            owner_subject="tenant-a",
            data=_lease_request("agent-a", reservation="src/shared.txt"),
        )
        lease_id = initial.id
        token = initial.fencing_token

    barrier = threading.Barrier(2)

    def renew() -> tuple[str, int]:
        with Session(lease_pg_engine) as db:
            barrier.wait(timeout=8)
            try:
                lease = agent_coordination_service.renew_lease(
                    db,
                    owner_subject="tenant-a",
                    lease_id=lease_id,
                    holder_agent_id="agent-a",
                    fencing_token=token,
                    ttl_seconds=300,
                )
                return "renewed", lease.fencing_token
            except HTTPException as error:
                db.rollback()
                return "rejected", error.status_code

    def release() -> tuple[str, str]:
        with Session(lease_pg_engine) as db:
            barrier.wait(timeout=8)
            lease = agent_coordination_service.release_lease(
                db,
                owner_subject="tenant-a",
                lease_id=lease_id,
                actor_agent_id="agent-a",
                fencing_token=token,
            )
            return "released", lease.status

    with ThreadPoolExecutor(max_workers=2) as pool:
        renewed = pool.submit(renew)
        released = pool.submit(release)
        renew_result = renewed.result(timeout=20)
        release_result = released.result(timeout=20)

    assert release_result == ("released", "released")
    assert renew_result in (("renewed", token), ("rejected", 409))
    with Session(lease_pg_engine) as db:
        stored = db.get(ResourceLease, lease_id)
        assert stored is not None
        assert stored.status == "released"
        with pytest.raises(HTTPException) as expired:
            agent_coordination_service.renew_lease(
                db,
                owner_subject="tenant-a",
                lease_id=lease_id,
                holder_agent_id="agent-a",
                fencing_token=token,
                ttl_seconds=300,
            )
        assert expired.value.status_code == 409


def test_postgresql_guard_rejects_revocation_during_row_lock_wait(
    lease_pg_engine: Engine,
) -> None:
    with Session(lease_pg_engine) as db:
        granted = agent_coordination_service.acquire_lease(
            db,
            owner_subject="tenant-a",
            data=_lease_request("agent-a", reservation="src/shared.txt"),
        )
        lease_id = granted.id
        expected = granted.fencing_token
        guard = {
            "lease_id": lease_id,
            "room_id": "room-a",
            "agent_id": "agent-a",
            "fencing_token": expected,
            "branch_name": granted.branch_name,
            "worktree_path": granted.worktree_path,
            "base_commit": granted.base_commit,
            "expected_absent": True,
        }
    entered = threading.Event()

    def validate_guard() -> int:
        with Session(lease_pg_engine) as db:
            entered.set()
            try:
                agent_coordination_service.validate_write_context(
                    db,
                    owner_subject="tenant-a",
                    origin="server",
                    resource_id=None,
                    path="worktrees/agent-a/src/shared.txt",
                    data=guard,
                    lock_lease=True,
                )
            except HTTPException as error:
                return error.status_code
            return 200

    with Session(lease_pg_engine) as controller:
        current = (
            controller.query(ResourceLease)
            .filter_by(id=lease_id)
            .with_for_update()
            .one()
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(validate_guard)
            assert entered.wait(timeout=4)
            try:
                assert not pending.done()
                current.status = "revoked"
                controller.commit()
                assert pending.result(timeout=12) == 409
            finally:
                if controller.in_transaction():
                    controller.rollback()


def test_postgresql_guard_holds_row_lock_until_writer_commit(
    lease_pg_engine: Engine,
) -> None:
    with Session(lease_pg_engine) as db:
        granted = agent_coordination_service.acquire_lease(
            db,
            owner_subject="tenant-a",
            data=_lease_request("agent-a", reservation="src/shared.txt"),
        )
        guard = {
            "lease_id": granted.id,
            "room_id": "room-a",
            "agent_id": "agent-a",
            "fencing_token": granted.fencing_token,
            "branch_name": granted.branch_name,
            "worktree_path": granted.worktree_path,
            "base_commit": granted.base_commit,
            "expected_absent": True,
        }
        lease_id = granted.id

    started = threading.Event()

    def release_while_locked() -> str:
        with Session(lease_pg_engine) as db:
            started.set()
            return agent_coordination_service.release_lease(
                db,
                owner_subject="tenant-a",
                lease_id=lease_id,
                actor_agent_id="agent-a",
                fencing_token=guard["fencing_token"],
            ).status

    with Session(lease_pg_engine) as writer:
        granted_context = agent_coordination_service.validate_write_context(
            writer,
            owner_subject="tenant-a",
            origin="server",
            resource_id=None,
            path="worktrees/agent-a/src/shared.txt",
            data=guard,
            lock_lease=True,
        )
        assert granted_context is not None
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(release_while_locked)
            assert started.wait(timeout=4)
            time.sleep(0.2)
            assert not future.done()
            writer.commit()
            assert future.result(timeout=12) == "released"

    with Session(lease_pg_engine) as db:
        stored = db.get(ResourceLease, lease_id)
        assert stored is not None and stored.status == "released"
