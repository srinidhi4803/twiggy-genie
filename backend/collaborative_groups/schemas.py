"""Authenticated collaborative group contracts; no client-supplied identity or address."""

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from backend.auth.schemas import AllergenCode, Diet, ProfileConstraints
from backend.catalogue.categories import MealType
from backend.group_orders.schemas import Contract, GroupApplyResult, Money, SplitMode

RoomStatus = Literal["OPEN", "STAGED", "CLOSED"]
RoomRole = Literal["owner", "member"]


class RoomSettings(Contract):
    title: str = Field(default="Group order", min_length=1, max_length=80)
    budget: Money | None = None
    max_eta_minutes: int | None = Field(default=60, strict=True, ge=1, le=240)
    split_mode: SplitMode = "by_item"


class MemberPreferences(Contract):
    dish_query: str | None = Field(default=None, min_length=1, max_length=120)
    meal_type: MealType | None = None
    diet: Diet | None = None
    allergens: list[AllergenCode] = Field(default_factory=list, max_length=32)
    quantity: int = Field(default=1, strict=True, ge=1, le=100)
    budget: Money | None = None
    spice_min: int | None = Field(default=None, strict=True, ge=0, le=5)
    spice_max: int | None = Field(default=None, strict=True, ge=0, le=5)

    @field_validator("allergens", mode="before")
    @classmethod
    def normalize_allergens(cls, value):
        return ProfileConstraints.normalize_allergens(value)

    @model_validator(mode="after")
    def check_spice(self) -> Self:
        if (
            self.spice_min is not None
            and self.spice_max is not None
            and self.spice_min > self.spice_max
        ):
            raise ValueError("Invalid participant spice range")
        return self


class MemberUpdate(MemberPreferences):
    ready: bool = Field(default=False, strict=True)


class JoinRequest(Contract):
    invite_token: str = Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]{43}$")


class RoomPlanApply(Contract):
    group_plan_token: str = Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]{43}$")


class RoomSummary(Contract):
    id: UUID
    title: str
    status: RoomStatus
    role: RoomRole
    version: int
    created_at: datetime


class MemberView(Contract):
    user_id: UUID
    participant_id: str
    email: str | None
    role: RoomRole
    is_self: bool
    ready: bool
    preferences: MemberPreferences | None
    effective_diet: Diet | None
    effective_allergens: list[str] | None
    effective_budget: Money | None


class RoomView(RoomSummary):
    owner_id: UUID
    settings: RoomSettings
    delivery_city: str
    delivery_address: str | None
    owner_budget: Money | None
    invite_expires_at: datetime | None
    members: list[MemberView]
    staged_result: GroupApplyResult | None = None


class InviteGrant(Contract):
    group_id: UUID
    invite_token: str
    expires_at: datetime


class RoomCreated(Contract):
    group: RoomView
    invite: InviteGrant
