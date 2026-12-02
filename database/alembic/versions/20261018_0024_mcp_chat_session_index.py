from __future__ import annotations

from alembic import op
from gateway_api.migration_operations import create_index_concurrently
from sqlalchemy import inspect

revision = "20261018_0024"
down_revision = "20261018_0023"
deployment_compatibility = "expand"
branch_labels = None
depends_on = None
online_operations_prerequisite_revision = down_revision

_INDEX_NAME = "ix_agent_tool_calls_owner_chat_session_created"
online_operations = (
    create_index_concurrently(
        name=_INDEX_NAME,
        table="agent_tool_calls",
        columns=("owner_subject", "chat_session_ref", "created_at"),
    ),
)


def upgrade() -> None:
    connection = op.get_bind()
    exists = _INDEX_NAME in {
        item["name"] for item in inspect(connection).get_indexes("agent_tool_calls")
    }
    if exists:
        return
    bootstrap = bool(
        op.get_context().config.attributes.get("gateway_online_index_bootstrap")
    )
    if connection.dialect.name == "postgresql" and not bootstrap:
        raise RuntimeError("online index operation was not applied")
    op.create_index(
        _INDEX_NAME,
        "agent_tool_calls",
        ["owner_subject", "chat_session_ref", "created_at"],
    )


def downgrade() -> None:
    connection = op.get_bind()
    exists = _INDEX_NAME in {
        item["name"] for item in inspect(connection).get_indexes("agent_tool_calls")
    }
    if exists:
        op.drop_index(_INDEX_NAME, table_name="agent_tool_calls")
