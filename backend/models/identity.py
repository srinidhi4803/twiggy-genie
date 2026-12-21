from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Uuid,
    func,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.db import Base


class User(Base):
    __tablename__ = "users"

    __table_args__ = (
        CheckConstraint(
            """
            (is_evaluation AND email IS NULL AND password_hash IS NULL)
            OR
            (NOT is_evaluation AND email IS NOT NULL AND password_hash IS NOT NULL)
            """,
            name="ck_user_account_type",
        ),
        CheckConstraint(
            "email IS NULL OR email = lower(email)",
            name="ck_user_email_normalized",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)

    email: Mapped[str | None] = mapped_column(String(320), unique=True)

    password_hash: Mapped[str | None] = mapped_column(String(512))

    is_evaluation: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    profile: Mapped[UserProfile] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        uselist=False,
    )


class UserProfile(Base):
    __tablename__ = "user_profiles"

    __table_args__ = (
        CheckConstraint(
            "diet IN ('veg', 'jain', 'eggetarian', 'nonveg')",
            name="ck_profile_diet",
        ),
        CheckConstraint(
            "default_budget_paise > 0",
            name="ck_profile_budget",
        ),
        CheckConstraint(
            "latitude BETWEEN -90 AND 90",
            name="ck_profile_latitude",
        ),
        CheckConstraint(
            "longitude BETWEEN -180 AND 180",
            name="ck_profile_longitude",
        ),
        CheckConstraint("version >= 1", name="ck_profile_version"),
    )

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )

    diet: Mapped[str] = mapped_column(String(16))

    default_budget_paise: Mapped[int] = mapped_column(Integer)

    city: Mapped[str] = mapped_column(String(100))
    address_line: Mapped[str] = mapped_column(String(500))
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)

    version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))

    user: Mapped[User] = relationship(back_populates="profile")

    allergens: Mapped[list[UserAllergen]] = relationship(
        back_populates="profile",
        cascade="all, delete-orphan",
    )


class UserAllergen(Base):
    __tablename__ = "user_allergens"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user_profiles.user_id", ondelete="CASCADE"),
        primary_key=True,
    )

    allergen_code: Mapped[str] = mapped_column(String(32), primary_key=True)

    profile: Mapped[UserProfile] = relationship(back_populates="allergens")


class AccessToken(Base):
    __tablename__ = "access_tokens"

    __table_args__ = (
        CheckConstraint(
            "audience IN ('api', 'mcp')",
            name="ck_token_audience",
        ),
        CheckConstraint(
            "expires_at > created_at",
            name="ck_token_expiry",
        ),
        Index(
            "ix_access_tokens_user_audience",
            "user_id",
            "audience",
        ),
    )

    token_digest: Mapped[str] = mapped_column(String(64), primary_key=True)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))

    audience: Mapped[str] = mapped_column(String(16))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
