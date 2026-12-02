from __future__ import annotations

from alembic import op
from gateway_api.migration_operations import create_index_concurrently
from sqlalchemy import inspect

revision = "20260923_0021"
down_revision = "20260908_0020"
deployment_compatibility = "expand"
branch_labels = None
depends_on = None
online_operations_prerequisite_revision = down_revision

_INDEXES = (
    (
        "ix_command_sessions_updated_id",
        "command_sessions",
        ("updated_at", "id"),
    ),
    (
        "ix_command_sessions_owner_updated_id",
        "command_sessions",
        ("owner_subject", "updated_at", "id"),
    ),
    (
        "ix_file_change_sets_created_id",
        "file_change_sets",
        ("created_at", "id"),
    ),
    (
        "ix_file_change_sets_owner_created_id",
        "file_change_sets",
        ("owner_subject", "created_at", "id"),
    ),
    (
        "ix_audit_events_created_id",
        "audit_events",
        ("created_at", "id"),
    ),
)

online_operations = tuple(
    create_index_concurrently(
        name=name,
        table=table,
        columns=columns,
    )
    for name, table, columns in _INDEXES
)


def upgrade() -> None:
    bootstrap = bool(
        op.get_context().config.attributes.get("gateway_online_index_bootstrap")
    )
    connection = op.get_bind()
    inspector = inspect(connection)
    table_indexes = {
        table: {item["name"] for item in inspector.get_indexes(table)}
        for _name, table, _columns in _INDEXES
    }
    for operation in online_operations:
        if operation.name in table_indexes[operation.table]:
            continue
        if connection.dialect.name == "postgresql" and not bootstrap:
            raise RuntimeError(
                f"online index operation was not applied: {operation.name}"
            )
        op.create_index(
            operation.name,
            operation.table,
            list(operation.columns),
        )


def downgrade() -> None:
    connection = op.get_bind()
    for operation in reversed(online_operations):
        indexes = {
            item["name"] for item in inspect(connection).get_indexes(operation.table)
        }
        if operation.name in indexes:
            op.drop_index(operation.name, table_name=operation.table)
