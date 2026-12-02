from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "20261018_0023"
down_revision = "20261008_0022"
deployment_compatibility = "expand"
branch_labels = None
depends_on = None


def upgrade() -> None:
    existing = {column["name"] for column in inspect(op.get_bind()).get_columns("agent_tool_calls")}
    if "chat_session_ref" not in existing:
        op.add_column(
            "agent_tool_calls",
            sa.Column("chat_session_ref", sa.String(length=64), nullable=True),
        )


def downgrade() -> None:
    existing = {column["name"] for column in inspect(op.get_bind()).get_columns("agent_tool_calls")}
    if "chat_session_ref" in existing:
        op.drop_column("agent_tool_calls", "chat_session_ref")
