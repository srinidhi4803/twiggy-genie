"""Add isolated collaborative group rooms and memberships."""

import sqlalchemy as sa
from alembic import op

revision = "f1a09c10a001"
down_revision = "e781b4c291af"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "group_rooms",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "owner_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("title", sa.String(80), nullable=False),
        sa.Column("status", sa.String(16), server_default=sa.text("'OPEN'"), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("settings", sa.JSON(none_as_null=True), nullable=False),
        sa.Column("invite_digest", sa.String(64), unique=True),
        sa.Column("invite_expires_at", sa.DateTime(timezone=True)),
        sa.Column("plan_digest", sa.String(64)),
        sa.Column("plan_expires_at", sa.DateTime(timezone=True)),
        sa.Column("plan_payload", sa.JSON(none_as_null=True)),
        sa.Column("staged_result", sa.JSON(none_as_null=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("status IN ('OPEN', 'STAGED', 'CLOSED')", name="ck_group_room_status"),
        sa.CheckConstraint("version >= 1", name="ck_group_room_version"),
        sa.CheckConstraint(
            "(invite_digest IS NULL AND invite_expires_at IS NULL) OR "
            "(invite_digest IS NOT NULL AND invite_expires_at IS NOT NULL)",
            name="ck_group_room_invite",
        ),
        sa.CheckConstraint(
            "(plan_digest IS NULL AND plan_expires_at IS NULL AND plan_payload IS NULL) OR "
            "(plan_digest IS NOT NULL AND plan_expires_at IS NOT NULL AND plan_payload IS NOT NULL)",
            name="ck_group_room_plan",
        ),
    )
    op.create_index("ix_group_rooms_owner_id", "group_rooms", ["owner_id"])
    op.create_table(
        "group_room_members",
        sa.Column(
            "group_id",
            sa.Uuid(),
            sa.ForeignKey("group_rooms.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("preferences", sa.JSON(none_as_null=True), nullable=False),
        sa.Column("ready_profile_version", sa.Integer()),
        sa.Column(
            "joined_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "ready_profile_version IS NULL OR ready_profile_version >= 1",
            name="ck_group_member_ready_profile",
        ),
    )
    op.create_index("ix_group_room_members_user_id", "group_room_members", ["user_id"])


def downgrade():
    op.drop_index("ix_group_room_members_user_id", table_name="group_room_members")
    op.drop_table("group_room_members")
    op.drop_index("ix_group_rooms_owner_id", table_name="group_rooms")
    op.drop_table("group_rooms")
