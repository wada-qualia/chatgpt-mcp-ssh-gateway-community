from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "20261008_0022"
down_revision = "20260923_0021"
deployment_compatibility = "expand"
branch_labels = None
depends_on = None


def _ensure_index(table: str, name: str, columns: list[str]) -> None:
    indexes = {entry["name"] for entry in inspect(op.get_bind()).get_indexes(table)}
    if name not in indexes:
        op.create_index(name, table, columns)


def upgrade() -> None:
    existing = set(inspect(op.get_bind()).get_table_names())
    if "device_groups" not in existing:
        op.create_table(
            "device_groups",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("owner_subject", sa.String(255), nullable=False),
            sa.Column("name", sa.String(160), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("owner_subject", "name", name="uq_device_groups_owner_name"),
        )
    _ensure_index("device_groups", "ix_device_groups_owner_subject", ["owner_subject"])
    if "device_group_memberships" not in existing:
        op.create_table(
            "device_group_memberships",
            sa.Column(
                "group_id",
                sa.String(36),
                sa.ForeignKey("device_groups.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column(
                "device_id",
                sa.String(36),
                sa.ForeignKey("devices.id", ondelete="CASCADE"),
                primary_key=True,
            ),
        )
    _ensure_index(
        "device_group_memberships",
        "ix_device_group_memberships_device_id",
        ["device_id"],
    )
    required = {
        "device_groups": {"id", "owner_subject", "name", "description", "created_at", "updated_at"},
        "device_group_memberships": {"group_id", "device_id"},
    }
    for table, columns in required.items():
        present = {entry["name"] for entry in inspect(op.get_bind()).get_columns(table)}
        if not columns.issubset(present):
            raise RuntimeError("Incomplete SSH device group schema: " + table)


def downgrade() -> None:
    connection = op.get_bind()
    group_count = connection.execute(sa.text("SELECT COUNT(*) FROM device_groups")).scalar_one()
    membership_count = connection.execute(
        sa.text("SELECT COUNT(*) FROM device_group_memberships")
    ).scalar_one()
    if group_count or membership_count:
        raise RuntimeError("Refusing downgrade: existing SSH device group data must be preserved")
    op.drop_index("ix_device_group_memberships_device_id", table_name="device_group_memberships")
    op.drop_table("device_group_memberships")
    op.drop_index("ix_device_groups_owner_subject", table_name="device_groups")
    op.drop_table("device_groups")
