"""Persistent collaborative rooms; cart/order ownership remains with the organizer."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.db import Base


class GroupRoom(Base):
    __tablename__ = "group_rooms"
    __table_args__ = (
        CheckConstraint("status IN ('OPEN', 'STAGED', 'CLOSED')", name="ck_group_room_status"),
        CheckConstraint("version >= 1", name="ck_group_room_version"),
        CheckConstraint(
            "(invite_digest IS NULL AND invite_expires_at IS NULL) OR "
            "(invite_digest IS NOT NULL AND invite_expires_at IS NOT NULL)",
            name="ck_group_room_invite",
        ),
        CheckConstraint(
            "(plan_digest IS NULL AND plan_expires_at IS NULL AND plan_payload IS NULL) OR "
            "(plan_digest IS NOT NULL AND plan_expires_at IS NOT NULL AND plan_payload IS NOT NULL)",
            name="ck_group_room_plan",
        ),
        Index("ix_group_rooms_owner_id", "owner_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(16), default="OPEN", server_default=text("'OPEN'"))
    version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    settings: Mapped[dict] = mapped_column(JSON(none_as_null=True))
    chat_state: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    invite_digest: Mapped[str | None] = mapped_column(String(64), unique=True)
    invite_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    plan_digest: Mapped[str | None] = mapped_column(String(64))
    plan_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    plan_payload: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    staged_result: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GroupRoomMember(Base):
    __tablename__ = "group_room_members"
    __table_args__ = (
        CheckConstraint(
            "ready_profile_version IS NULL OR ready_profile_version >= 1",
            name="ck_group_member_ready_profile",
        ),
        Index("ix_group_room_members_user_id", "user_id"),
    )

    group_id: Mapped[UUID] = mapped_column(
        ForeignKey("group_rooms.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    preferences: Mapped[dict] = mapped_column(JSON(none_as_null=True))
    ready_profile_version: Mapped[int | None] = mapped_column(Integer)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
