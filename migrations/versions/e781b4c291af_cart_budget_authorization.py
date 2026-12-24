"""Add cart-specific budget authorization."""

import sqlalchemy as sa
from alembic import op

revision = "e781b4c291af"
down_revision = "d093c56b8c11"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "carts",
        sa.Column("approved_budget_paise", sa.Integer(), nullable=True),
    )

    op.add_column(
        "carts",
        sa.Column(
            "approved_budget_profile_version",
            sa.Integer(),
            nullable=True,
        ),
    )

    op.create_check_constraint(
        "ck_cart_approved_budget",
        "carts",
        "(approved_budget_paise IS NULL AND "
        "approved_budget_profile_version IS NULL) OR "
        "(approved_budget_paise IS NOT NULL AND "
        "approved_budget_paise > 0 AND "
        "approved_budget_profile_version IS NOT NULL)",
    )


def downgrade():
    op.drop_constraint(
        "ck_cart_approved_budget",
        "carts",
        type_="check",
    )
    op.drop_column("carts", "approved_budget_profile_version")
    op.drop_column("carts", "approved_budget_paise")
