from __future__ import annotations

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.db import Base

dish_allergens = Table(
    "dish_allergens",
    Base.metadata,
    Column(
        "dish_id",
        String(16),
        ForeignKey("dishes.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "allergen_code",
        String(32),
        ForeignKey("allergens.code", ondelete="RESTRICT"),
        primary_key=True,
    ),
    Index("ix_dish_allergens_code", "allergen_code"),
)


class Restaurant(Base):
    __tablename__ = "restaurants"

    __table_args__ = (
        CheckConstraint("latitude BETWEEN -90 AND 90", name="ck_restaurant_latitude"),
        CheckConstraint("longitude BETWEEN -180 AND 180", name="ck_restaurant_longitude"),
        CheckConstraint("rating BETWEEN 0 AND 5", name="ck_restaurant_rating"),
        CheckConstraint("price_band BETWEEN 1 AND 4", name="ck_restaurant_price_band"),
        Index("ix_restaurants_city_open", "city", "is_open"),
        Index("ix_restaurants_city_cuisine", "city", "cuisine"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    city: Mapped[str] = mapped_column(String(100))
    cuisine: Mapped[str] = mapped_column(String(100))

    description_untrusted: Mapped[str] = mapped_column(Text)

    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)

    rating: Mapped[float] = mapped_column(Float)
    open_hours: Mapped[str] = mapped_column(String(50))
    is_open: Mapped[bool] = mapped_column(Boolean)
    price_band: Mapped[int] = mapped_column(Integer)

    dishes: Mapped[list[Dish]] = relationship(back_populates="restaurant")


class Allergen(Base):
    __tablename__ = "allergens"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)


class Dish(Base):
    __tablename__ = "dishes"

    __table_args__ = (
        UniqueConstraint("id", "restaurant_id", name="uq_dish_id_restaurant"),
        CheckConstraint(
            "veg_type IN ('veg', 'egg', 'nonveg')",
            name="ck_dish_veg_type",
        ),
        CheckConstraint(
            "NOT jain_friendly OR veg_type = 'veg'",
            name="ck_dish_jain_compatibility",
        ),
        CheckConstraint(
            "spice_level BETWEEN 0 AND 5",
            name="ck_dish_spice_level",
        ),
        CheckConstraint("price_paise > 0", name="ck_dish_price"),
        CheckConstraint("prep_minutes > 0", name="ck_dish_prep_time"),
        CheckConstraint("rating BETWEEN 0 AND 5", name="ck_dish_rating"),
        Index(
            "ix_dishes_restaurant_diet_price",
            "restaurant_id",
            "veg_type",
            "price_paise",
        ),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)

    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id", ondelete="RESTRICT"))

    name: Mapped[str] = mapped_column(String(200))
    veg_type: Mapped[str] = mapped_column(String(10))
    jain_friendly: Mapped[bool] = mapped_column(Boolean)
    spice_level: Mapped[int] = mapped_column(Integer)

    price_paise: Mapped[int] = mapped_column(Integer)
    prep_minutes: Mapped[int] = mapped_column(Integer)
    rating: Mapped[float] = mapped_column(Float)

    restaurant: Mapped[Restaurant] = relationship(back_populates="dishes")

    allergens: Mapped[list[Allergen]] = relationship(secondary=dish_allergens)
