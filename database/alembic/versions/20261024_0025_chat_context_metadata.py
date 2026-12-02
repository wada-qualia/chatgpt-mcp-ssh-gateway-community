from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "20261024_0025"
down_revision = "20261018_0024"
deployment_compatibility = "expand"
branch_labels = None
depends_on = None


def upgrade() -> None:
    existing = {column["name"] for column in inspect(op.get_bind()).get_columns("chat_contexts")}
    if "title" not in existing:
        op.add_column("chat_contexts", sa.Column("title", sa.String(length=255), nullable=True))
    if "model_id" not in existing:
        op.add_column("chat_contexts", sa.Column("model_id", sa.String(length=128), nullable=True))


def downgrade() -> None:
    existing = {column["name"] for column in inspect(op.get_bind()).get_columns("chat_contexts")}
    if "model_id" in existing:
        op.drop_column("chat_contexts", "model_id")
    if "title" in existing:
        op.drop_column("chat_contexts", "title")
