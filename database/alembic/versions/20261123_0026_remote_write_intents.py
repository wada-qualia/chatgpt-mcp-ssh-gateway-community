from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "20261123_0026"
down_revision = "20261024_0025"
deployment_compatibility = "expand"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if inspect(connection).has_table("remote_write_intents"):
        return
    op.create_table(
        "remote_write_intents",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("owner_subject", sa.String(length=255), nullable=False),
        sa.Column("client_id", sa.String(length=160), nullable=False),
        sa.Column("connection_instance_id", sa.String(length=64), nullable=False),
        sa.Column("request_id", sa.String(length=36), nullable=False),
        sa.Column("lease_id", sa.String(length=36), nullable=False),
        sa.Column("fencing_token", sa.Integer(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("arguments_sha256", sa.String(length=64), nullable=False),
        sa.Column("expected_sha256", sa.String(length=64), nullable=True),
        sa.Column("expected_absent", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("reason_code", sa.String(length=60), nullable=True),
        sa.Column("after_sha256", sa.String(length=64), nullable=True),
        sa.Column("file_change_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "owner_subject", "request_id",
            name="uq_remote_write_intent_owner_request",
        ),
        sa.CheckConstraint(
            "status in ('prepared', 'authorized', 'unknown_outcome', 'confirmed')",
            name="ck_remote_write_intent_status",
        ),
    )
    op.create_index(
        "ix_remote_write_intents_owner_status_updated",
        "remote_write_intents",
        ["owner_subject", "status", "updated_at"],
    )


def downgrade() -> None:
    connection = op.get_bind()
    if not inspect(connection).has_table("remote_write_intents"):
        return
    if connection.execute(
        sa.text("SELECT count(*) FROM remote_write_intents")
    ).scalar_one() != 0:
        raise RuntimeError("Cannot downgrade nonempty remote write intent ledger")
    op.drop_index(
        "ix_remote_write_intents_owner_status_updated",
        table_name="remote_write_intents",
    )
    op.drop_table("remote_write_intents")
