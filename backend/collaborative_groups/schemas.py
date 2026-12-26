"""Authenticated collaborative group contracts; no client-supplied identity or address."""

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from backend.auth.schemas import AllergenCode, Diet, ProfileConstraints
from backend.catalogue.categories import MealType
from backend.collaborative_groups.chat_schemas import ChatPayload
from backend.group_orders.schemas import Contract, GroupApplyResult, Money, SplitMode

RoomStatus = Literal["OPEN", "STAGED", "CLOSED"]
RoomRole = Literal["owner", "member"]
ChatPhase = Literal["LOBBY", "CHAT"]


class RoomSettings(Contract):
    title: str = Field(default="Group order", min_length=1, max_length=80)
    budget: Money | None = None
    max_eta_minutes: int | None = Field(default=60, strict=True, ge=1, le=240)
    split_mode: SplitMode = "by_item"


class ChatRoomCreate(RoomSettings):
    """Explicit room-specific caps; never a grant to the organizer's cart."""

    budget: Money = Field(...)
    personal_budget: Money
    expected_members: int = Field(strict=True, ge=2, le=20)

    @model_validator(mode="after")
    def check_personal_budget(self) -> Self:
        if self.personal_budget > self.budget:
            raise ValueError("Personal budget cannot exceed the group budget")
        return self


class ChatLobbyUpdate(Contract):
    """The only participant-controlled setup fields in chat mode."""

    budget: Money
    ready: bool = Field(default=False, strict=True)


class ChatLobbyState(Contract):
    """Private persisted state — profile versions never exposed to clients."""

    phase: ChatPhase = "LOBBY"
    expected_members: int = Field(strict=True, ge=2, le=20)
    started_at: datetime | None = None
    profile_versions: dict[str, int] = Field(default_factory=dict)
    conversation: ChatPayload = Field(default_factory=ChatPayload)

    @model_validator(mode="after")
    def check_phase(self) -> Self:
        if self.phase == "LOBBY" and (self.started_at is not None or self.profile_versions
                                      or self.conversation.messages or self.conversation.selections
                                      or self.conversation.confirmed or self.conversation.placed_at is not None):
            raise ValueError("Lobby cannot contain an active chat snapshot")
        if self.phase == "CHAT" and (
            self.started_at is None or len(self.profile_versions) != self.expected_members
        ):
            raise ValueError("Chat requires a complete readiness snapshot")
        return self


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
    workflow: Literal["preferences", "chat"] = "preferences"
    chat_phase: ChatPhase | None = None
    expected_members: int | None = Field(default=None, ge=2, le=20)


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
    chat_started_at: datetime | None = None


class InviteGrant(Contract):
    group_id: UUID
    invite_token: str
    expires_at: datetime


class RoomCreated(Contract):
    group: RoomView
    invite: InviteGrant
