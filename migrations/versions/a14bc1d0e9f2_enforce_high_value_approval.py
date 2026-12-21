"""Enforce high value approval before confirmation consumption."""

from alembic import op

revision = "a14bc1d0e9f2"
down_revision = "8d1a2800a885"
branch_labels = None
depends_on = None


def upgrade():
    op.create_check_constraint(
        "ck_confirmation_consumed_requires_approval",
        "checkout_confirmations",
        "consumed_at IS NULL OR NOT requires_high_value_approval "
        "OR (approved_at IS NOT NULL AND approved_at <= consumed_at)",
    )


def downgrade():
    op.drop_constraint(
        "ck_confirmation_consumed_requires_approval",
        "checkout_confirmations",
        type_="check",
    )
