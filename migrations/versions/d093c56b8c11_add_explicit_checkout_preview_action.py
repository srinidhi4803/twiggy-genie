"""Add explicit checkout preview action."""

from alembic import op

revision = "d093c56b8c11"
down_revision = "4c44be1c5b72"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint("ck_genie_turn_action", "genie_turns", type_="check")
    op.drop_constraint("ck_genie_turn_input", "genie_turns", type_="check")

    op.create_check_constraint(
        "ck_genie_turn_action",
        "genie_turns",
        """
        action IN (
            'MESSAGE',
            'PREVIEW_CHECKOUT',
            'CONFIRM_CHECKOUT',
            'CONFIRM_HIGH_VALUE',
            'DECLINE_CHECKOUT'
        )
        """,
    )

    op.create_check_constraint(
        "ck_genie_turn_input",
        "genie_turns",
        """
        (
            action = 'MESSAGE'
            AND user_message IS NOT NULL
            AND char_length(btrim(user_message)) BETWEEN 1 AND 4000
        )
        OR (
            action = 'PREVIEW_CHECKOUT'
            AND user_message IS NULL
            AND target_checkout_id IS NULL
        )
        OR (
            action NOT IN ('MESSAGE', 'PREVIEW_CHECKOUT')
            AND target_checkout_id IS NOT NULL
        )
        """,
    )


def downgrade():
    op.drop_constraint("ck_genie_turn_action", "genie_turns", type_="check")
    op.drop_constraint("ck_genie_turn_input", "genie_turns", type_="check")

    op.create_check_constraint(
        "ck_genie_turn_action",
        "genie_turns",
        """
        action IN (
            'MESSAGE',
            'CONFIRM_CHECKOUT',
            'CONFIRM_HIGH_VALUE',
            'DECLINE_CHECKOUT'
        )
        """,
    )

    op.create_check_constraint(
        "ck_genie_turn_input",
        "genie_turns",
        """
        (
            action = 'MESSAGE'
            AND user_message IS NOT NULL
            AND char_length(btrim(user_message)) BETWEEN 1 AND 4000
        )
        OR (
            action <> 'MESSAGE'
            AND target_checkout_id IS NOT NULL
        )
        """,
    )
