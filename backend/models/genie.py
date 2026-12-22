from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.db import Base

ACTIVE_CHECKOUT_STATES = (
    "AWAITING_CONFIRMATION",
    "AWAITING_HIGH_VALUE_CONFIRMATION",
    "AUTHORIZED",
    "SUBMITTING",
    "UNKNOWN",
)


class GenieConversation(Base):
    __tablename__ = "genie_conversations"

    __table_args__ = (
        UniqueConstraint(
            "id",
            "user_id",
            name="uq_genie_conversation_owner",
        ),
        CheckConstraint(
            "next_turn_number >= 1 AND context_version >= 0",
            name="ck_genie_conversation_versions",
        ),
        CheckConstraint(
            "jsonb_typeof(context_state) = 'object'",
            name="ck_genie_conversation_context",
        ),
        Index(
            "ix_genie_conversations_user_updated",
            "user_id",
            "updated_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))

    title: Mapped[str] = mapped_column(
        String(120),
        default="New conversation",
        server_default=text("'New conversation'"),
    )

    next_turn_number: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))

    context_version: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))

    context_state: Mapped[dict] = mapped_column(
        JSONB,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GenieTurn(Base):
    __tablename__ = "genie_turns"

    __table_args__ = (
        ForeignKeyConstraint(
            ["conversation_id", "user_id"],
            ["genie_conversations.id", "genie_conversations.user_id"],
            ondelete="CASCADE",
            name="fk_genie_turn_conversation_owner",
        ),
        UniqueConstraint(
            "id",
            "conversation_id",
            "user_id",
            name="uq_genie_turn_conversation_owner",
        ),
        UniqueConstraint(
            "conversation_id",
            "client_request_id",
            name="uq_genie_turn_request",
        ),
        UniqueConstraint(
            "conversation_id",
            "turn_number",
            name="uq_genie_turn_number",
        ),
        CheckConstraint(
            "turn_number >= 1 AND next_event_sequence >= 1",
            name="ck_genie_turn_sequence",
        ),
        CheckConstraint(
            """
            status IN (
                'RUNNING', 'COMPLETED', 'FAILED', 'INTERRUPTED'
            )
            """,
            name="ck_genie_turn_status",
        ),
        CheckConstraint(
            """
            action IN (
                'MESSAGE',
                'PREVIEW_CHECKOUT',
                'CONFIRM_CHECKOUT',
                'CONFIRM_HIGH_VALUE',
                'DECLINE_CHECKOUT'
            )
            """,
            name="ck_genie_turn_action",
        ),
        CheckConstraint(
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
            name="ck_genie_turn_input",
        ),
        CheckConstraint(
            """
            (
                status = 'RUNNING'
                AND lease_expires_at IS NOT NULL
                AND finished_at IS NULL
            )
            OR (
                status <> 'RUNNING'
                AND lease_expires_at IS NULL
                AND finished_at IS NOT NULL
            )
            """,
            name="ck_genie_turn_execution_state",
        ),
        CheckConstraint(
            """
            status <> 'COMPLETED'
            OR (
                assistant_message IS NOT NULL
                AND char_length(btrim(assistant_message)) > 0
            )
            """,
            name="ck_genie_turn_completed_response",
        ),
        CheckConstraint(
            """
            (input_tokens IS NULL OR input_tokens >= 0)
            AND (output_tokens IS NULL OR output_tokens >= 0)
            AND (cost_microusd IS NULL OR cost_microusd >= 0)
            """,
            name="ck_genie_turn_usage",
        ),
        Index(
            "uq_genie_running_turn_per_user",
            "user_id",
            unique=True,
            postgresql_where=text("status = 'RUNNING'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)

    conversation_id: Mapped[UUID] = mapped_column(Uuid)
    user_id: Mapped[UUID] = mapped_column(Uuid)

    client_request_id: Mapped[UUID] = mapped_column(Uuid)

    turn_number: Mapped[int] = mapped_column(Integer)

    action: Mapped[str] = mapped_column(String(32), default="MESSAGE")

    user_message: Mapped[str | None] = mapped_column(Text)

    # A submitted UI reference, validated by the orchestration service.
    target_checkout_id: Mapped[UUID | None] = mapped_column(Uuid)

    assistant_message: Mapped[str | None] = mapped_column(Text)

    status: Mapped[str] = mapped_column(String(20))

    execution_id: Mapped[UUID] = mapped_column(Uuid, default=uuid4)

    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    next_event_sequence: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))

    model_provider: Mapped[str | None] = mapped_column(String(64))
    model_name: Mapped[str | None] = mapped_column(String(160))

    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)

    # NULL means unavailable, not a zero-cost inference.
    cost_microusd: Mapped[int | None] = mapped_column(BigInteger)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GenieEvent(Base):
    __tablename__ = "genie_events"

    __table_args__ = (
        CheckConstraint(
            "sequence >= 1",
            name="ck_genie_event_sequence",
        ),
        CheckConstraint(
            """
            event_type IN (
                'turn_started',
                'tool_started',
                'tool_completed',
                'tool_failed',
                'clarification_requested',
                'checkout_preview',
                'confirmation_required',
                'order_placed',
                'assistant_message',
                'turn_completed',
                'turn_error',
                'turn_interrupted'
            )
            """,
            name="ck_genie_event_type",
        ),
        CheckConstraint(
            "jsonb_typeof(payload) = 'object'",
            name="ck_genie_event_payload",
        ),
    )

    turn_id: Mapped[UUID] = mapped_column(
        ForeignKey("genie_turns.id", ondelete="CASCADE"),
        primary_key=True,
    )

    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)

    event_type: Mapped[str] = mapped_column(String(40))

    payload: Mapped[dict] = mapped_column(JSONB)

    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class GenieCheckout(Base):
    __tablename__ = "genie_checkouts"

    __table_args__ = (
        ForeignKeyConstraint(
            ["conversation_id", "user_id"],
            ["genie_conversations.id", "genie_conversations.user_id"],
            ondelete="CASCADE",
            name="fk_genie_checkout_conversation_owner",
        ),
        ForeignKeyConstraint(
            ["preview_turn_id", "conversation_id", "user_id"],
            [
                "genie_turns.id",
                "genie_turns.conversation_id",
                "genie_turns.user_id",
            ],
            ondelete="CASCADE",
            name="fk_genie_checkout_preview_turn",
        ),
        ForeignKeyConstraint(
            ["first_approval_turn_id", "conversation_id", "user_id"],
            [
                "genie_turns.id",
                "genie_turns.conversation_id",
                "genie_turns.user_id",
            ],
            ondelete="CASCADE",
            name="fk_genie_checkout_first_approval",
        ),
        ForeignKeyConstraint(
            ["second_approval_turn_id", "conversation_id", "user_id"],
            [
                "genie_turns.id",
                "genie_turns.conversation_id",
                "genie_turns.user_id",
            ],
            ondelete="CASCADE",
            name="fk_genie_checkout_second_approval",
        ),
        ForeignKeyConstraint(
            ["confirmation_digest", "user_id"],
            [
                "checkout_confirmations.token_digest",
                "checkout_confirmations.user_id",
            ],
            ondelete="CASCADE",
            name="fk_genie_checkout_commerce_confirmation",
        ),
        UniqueConstraint(
            "confirmation_digest",
            name="uq_genie_checkout_confirmation",
        ),
        CheckConstraint(
            """
            status IN (
                'AWAITING_CONFIRMATION',
                'AWAITING_HIGH_VALUE_CONFIRMATION',
                'AUTHORIZED',
                'SUBMITTING',
                'UNKNOWN',
                'PLACED',
                'DECLINED',
                'INVALIDATED',
                'EXPIRED'
            )
            """,
            name="ck_genie_checkout_status",
        ),
        CheckConstraint(
            """
            total_paise > 0
            AND requires_high_value_approval = (total_paise > 200000)
            """,
            name="ck_genie_checkout_total",
        ),
        CheckConstraint(
            """
            first_approval_turn_id IS NULL
            OR first_approval_turn_id <> preview_turn_id
            """,
            name="ck_genie_checkout_subsequent_approval",
        ),
        CheckConstraint(
            """
            second_approval_turn_id IS NULL
            OR (
                requires_high_value_approval
                AND first_approval_turn_id IS NOT NULL
                AND second_approval_turn_id <> first_approval_turn_id
                AND second_approval_turn_id <> preview_turn_id
            )
            """,
            name="ck_genie_checkout_distinct_approvals",
        ),
        CheckConstraint(
            """
            status <> 'AWAITING_CONFIRMATION'
            OR first_approval_turn_id IS NULL
            """,
            name="ck_genie_checkout_initial_state",
        ),
        CheckConstraint(
            """
            status <> 'AWAITING_HIGH_VALUE_CONFIRMATION'
            OR (
                requires_high_value_approval
                AND first_approval_turn_id IS NOT NULL
                AND second_approval_turn_id IS NULL
            )
            """,
            name="ck_genie_checkout_high_value_state",
        ),
        CheckConstraint(
            """
            status NOT IN (
                'AUTHORIZED', 'SUBMITTING', 'UNKNOWN', 'PLACED'
            )
            OR (
                first_approval_turn_id IS NOT NULL
                AND (
                    NOT requires_high_value_approval
                    OR second_approval_turn_id IS NOT NULL
                )
            )
            """,
            name="ck_genie_checkout_requires_approval",
        ),
        CheckConstraint(
            """
            jsonb_typeof(preview) = 'object'
            AND NOT (preview ? 'confirmation_id')
            AND NOT (preview ? 'token')
            """,
            name="ck_genie_checkout_safe_preview",
        ),
        CheckConstraint(
            """
            (
                status IN (
                    'AWAITING_CONFIRMATION',
                    'AWAITING_HIGH_VALUE_CONFIRMATION',
                    'AUTHORIZED',
                    'SUBMITTING',
                    'UNKNOWN'
                )
                AND confirmation_ciphertext IS NOT NULL
                AND closed_at IS NULL
            )
            OR (
                status IN (
                    'PLACED', 'DECLINED', 'INVALIDATED', 'EXPIRED'
                )
                AND confirmation_ciphertext IS NULL
                AND closed_at IS NOT NULL
            )
            """,
            name="ck_genie_checkout_secret_lifecycle",
        ),
        CheckConstraint(
            "expires_at > created_at",
            name="ck_genie_checkout_expiry",
        ),
        Index(
            "uq_genie_active_checkout_per_user",
            "user_id",
            unique=True,
            postgresql_where=text(
                "status IN ("
                "'AWAITING_CONFIRMATION', "
                "'AWAITING_HIGH_VALUE_CONFIRMATION', "
                "'AUTHORIZED', 'SUBMITTING', 'UNKNOWN')"
            ),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)

    conversation_id: Mapped[UUID] = mapped_column(Uuid)
    user_id: Mapped[UUID] = mapped_column(Uuid)

    preview_turn_id: Mapped[UUID] = mapped_column(Uuid)

    first_approval_turn_id: Mapped[UUID | None] = mapped_column(Uuid)
    second_approval_turn_id: Mapped[UUID | None] = mapped_column(Uuid)

    confirmation_digest: Mapped[str] = mapped_column(String(64))

    # Only encrypted confirmation credentials belong in this column.
    confirmation_ciphertext: Mapped[str | None] = mapped_column(Text)

    preview: Mapped[dict] = mapped_column(JSONB)

    total_paise: Mapped[int] = mapped_column(Integer)

    requires_high_value_approval: Mapped[bool] = mapped_column(Boolean)

    status: Mapped[str] = mapped_column(String(40))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
