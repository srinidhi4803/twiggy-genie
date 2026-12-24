from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.db import Base


class Cart(Base):
    __tablename__ = "carts"

    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_cart_id_user"),
        UniqueConstraint("id", "restaurant_id", name="uq_cart_id_restaurant"),
        CheckConstraint("version >= 1", name="ck_cart_version"),
        CheckConstraint(
            "(approved_budget_paise IS NULL AND "
            "approved_budget_profile_version IS NULL) OR "
            "(approved_budget_paise IS NOT NULL AND "
            "approved_budget_paise > 0 AND "
            "approved_budget_profile_version IS NOT NULL)",
            name="ck_cart_approved_budget",
        ),
        CheckConstraint(
            """
            requested_diet IS NULL
            OR requested_diet IN ('veg', 'jain', 'eggetarian', 'nonveg')
            """,
            name="ck_cart_requested_diet",
        ),
        CheckConstraint(
            "requested_budget_paise IS NULL OR requested_budget_paise > 0",
            name="ck_cart_budget",
        ),
        CheckConstraint(
            "max_eta_minutes IS NULL OR max_eta_minutes BETWEEN 1 AND 240",
            name="ck_cart_eta",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        unique=True,
    )

    restaurant_id: Mapped[str | None] = mapped_column(
        ForeignKey("restaurants.id", ondelete="RESTRICT")
    )

    version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))

    requested_diet: Mapped[str | None] = mapped_column(String(16))

    requested_budget_paise: Mapped[int | None] = mapped_column(Integer)

    approved_budget_paise: Mapped[int | None] = mapped_column(Integer)
    approved_budget_profile_version: Mapped[int | None] = mapped_column(Integer)

    max_eta_minutes: Mapped[int | None] = mapped_column(Integer)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class CartItem(Base):
    __tablename__ = "cart_items"

    __table_args__ = (
        ForeignKeyConstraint(
            ["cart_id", "restaurant_id"],
            ["carts.id", "carts.restaurant_id"],
            ondelete="CASCADE",
            name="fk_cart_item_cart_restaurant",
        ),
        ForeignKeyConstraint(
            ["dish_id", "restaurant_id"],
            ["dishes.id", "dishes.restaurant_id"],
            ondelete="RESTRICT",
            name="fk_cart_item_dish_restaurant",
        ),
        CheckConstraint(
            "quantity BETWEEN 1 AND 100",
            name="ck_cart_item_quantity",
        ),
        Index("ix_cart_items_dish_id", "dish_id"),
    )

    cart_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)

    dish_id: Mapped[str] = mapped_column(String(16), primary_key=True)

    restaurant_id: Mapped[str] = mapped_column(String(16))

    quantity: Mapped[int] = mapped_column(Integer)


class CartAllergen(Base):
    __tablename__ = "cart_allergens"

    cart_id: Mapped[UUID] = mapped_column(
        ForeignKey("carts.id", ondelete="CASCADE"),
        primary_key=True,
    )

    allergen_code: Mapped[str] = mapped_column(String(32), primary_key=True)
