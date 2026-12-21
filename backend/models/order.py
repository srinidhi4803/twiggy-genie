from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.db import Base

ORDER_STATUSES = (
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
    "CANCELLED",
)


class CheckoutConfirmation(Base):
    __tablename__ = "checkout_confirmations"

    __table_args__ = (
        CheckConstraint(
            "consumed_at IS NULL OR NOT requires_high_value_approval "
            "OR (approved_at IS NOT NULL AND approved_at <= consumed_at)",
            name="ck_confirmation_consumed_requires_approval",
        ),
        ForeignKeyConstraint(
            ["cart_id", "user_id"],
            ["carts.id", "carts.user_id"],
            ondelete="CASCADE",
            name="fk_confirmation_cart_owner",
        ),
        UniqueConstraint(
            "token_digest",
            "user_id",
            name="uq_confirmation_digest_owner",
        ),
        CheckConstraint(
            "char_length(token_digest) = 64",
            name="ck_confirmation_digest",
        ),
        CheckConstraint(
            "char_length(snapshot_hash) = 64",
            name="ck_confirmation_snapshot_hash",
        ),
        CheckConstraint(
            "cart_version >= 1 AND profile_version >= 1",
            name="ck_confirmation_versions",
        ),
        CheckConstraint(
            "total_paise > 0",
            name="ck_confirmation_total",
        ),
        CheckConstraint(
            "expires_at > created_at",
            name="ck_confirmation_expiry",
        ),
        CheckConstraint(
            "requires_high_value_approval = (total_paise > 200000)",
            name="ck_confirmation_high_value",
        ),
        CheckConstraint(
            """
            approved_at IS NULL
            OR (
                requires_high_value_approval
                AND approved_at >= created_at
                AND approved_at < expires_at
            )
            """,
            name="ck_confirmation_approval",
        ),
        CheckConstraint(
            """
            consumed_at IS NULL
            OR (
                consumed_at >= created_at
                AND consumed_at < expires_at
            )
            """,
            name="ck_confirmation_consumption",
        ),
        Index(
            "ix_confirmations_user_cart",
            "user_id",
            "cart_id",
        ),
    )

    token_digest: Mapped[str] = mapped_column(String(64), primary_key=True)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))

    cart_id: Mapped[UUID] = mapped_column(Uuid)

    cart_version: Mapped[int] = mapped_column(Integer)
    profile_version: Mapped[int] = mapped_column(Integer)

    snapshot_hash: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict] = mapped_column(JSONB)

    total_paise: Mapped[int] = mapped_column(Integer)

    requires_high_value_approval: Mapped[bool] = mapped_column(Boolean)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Order(Base):
    __tablename__ = "orders"

    __table_args__ = (
        ForeignKeyConstraint(
            ["confirmation_digest", "user_id"],
            ["checkout_confirmations.token_digest", "checkout_confirmations.user_id"],
            ondelete="RESTRICT",
            name="fk_order_confirmation_owner",
        ),
        CheckConstraint(
            """
            status IN (
                'PLACED', 'ACCEPTED', 'PREPARING',
                'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED'
            )
            """,
            name="ck_order_status",
        ),
        CheckConstraint(
            "total_paise > 0 AND eta_minutes > 0",
            name="ck_order_total_eta",
        ),
        CheckConstraint(
            """
            (status IN ('DELIVERED', 'CANCELLED') AND next_transition_at IS NULL)
            OR
            (status NOT IN ('DELIVERED', 'CANCELLED') AND next_transition_at IS NOT NULL)
            """,
            name="ck_order_transition_schedule",
        ),
        Index("ix_orders_user_created", "user_id", "created_at"),
        Index("ix_orders_next_transition", "status", "next_transition_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))

    confirmation_digest: Mapped[str] = mapped_column(String(64), unique=True)

    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id", ondelete="RESTRICT"))

    restaurant_name: Mapped[str] = mapped_column(String(200))

    status: Mapped[str] = mapped_column(String(24))

    total_paise: Mapped[int] = mapped_column(Integer)
    eta_minutes: Mapped[int] = mapped_column(Integer)

    city: Mapped[str] = mapped_column(String(100))
    delivery_address: Mapped[str] = mapped_column(String(500))
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    next_transition_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OrderItem(Base):
    __tablename__ = "order_items"

    __table_args__ = (
        CheckConstraint(
            "quantity BETWEEN 1 AND 100",
            name="ck_order_item_quantity",
        ),
        CheckConstraint(
            "unit_price_paise > 0 AND line_total_paise > 0",
            name="ck_order_item_prices",
        ),
        CheckConstraint(
            "line_total_paise = CAST(quantity AS BIGINT) * unit_price_paise",
            name="ck_order_item_line_total",
        ),
        CheckConstraint(
            "jsonb_typeof(allergens) = 'array'",
            name="ck_order_item_allergen_snapshot",
        ),
    )

    order_id: Mapped[UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"),
        primary_key=True,
    )

    dish_id: Mapped[str] = mapped_column(
        ForeignKey("dishes.id", ondelete="RESTRICT"),
        primary_key=True,
    )

    dish_name: Mapped[str] = mapped_column(String(200))
    quantity: Mapped[int] = mapped_column(Integer)

    unit_price_paise: Mapped[int] = mapped_column(Integer)
    line_total_paise: Mapped[int] = mapped_column(Integer)

    veg_type: Mapped[str] = mapped_column(String(10))
    jain_friendly: Mapped[bool] = mapped_column(Boolean)
    allergens: Mapped[list[str]] = mapped_column(JSONB)


class OrderEvent(Base):
    __tablename__ = "order_events"

    __table_args__ = (
        CheckConstraint(
            """
            status IN (
                'PLACED', 'ACCEPTED', 'PREPARING',
                'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED'
            )
            """,
            name="ck_order_event_status",
        ),
    )

    order_id: Mapped[UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"),
        primary_key=True,
    )

    status: Mapped[str] = mapped_column(String(24), primary_key=True)

    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
