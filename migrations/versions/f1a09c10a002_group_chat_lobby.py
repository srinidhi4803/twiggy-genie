"""Add opt-in group chat lobby state without changing existing rooms."""

import sqlalchemy as sa
from alembic import op

revision = "f1a09c10a002"
down_revision = "f1a09c10a001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("group_rooms", sa.Column("chat_state", sa.JSON(none_as_null=True)))


def downgrade():
    op.drop_column("group_rooms", "chat_state")
