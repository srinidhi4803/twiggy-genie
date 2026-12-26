"""Bounded, typed shared conversation and selection contracts."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from backend.catalogue.schemas import DishView
from backend.group_orders.schemas import Contract


class ChatOption(Contract):
    dish: DishView
    restaurant_name: str


class ChatMessage(Contract):
    id: UUID
    sender_id: UUID | None
    kind: Literal["member", "genie"]
    text: str
    at: datetime
    options: list[ChatOption] = Field(default_factory=list, max_length=8)
    request_id: UUID | None = None


class ChatSelection(Contract):
    dish: DishView
    restaurant_name: str


class ChatPayload(Contract):
    messages: list[ChatMessage] = Field(default_factory=list, max_length=200)
    selections: dict[str, list[ChatSelection]] = Field(default_factory=dict)
    confirmed: list[str] = Field(default_factory=list, max_length=20)
    placed_at: datetime | None = None


class ChatSend(Contract):
    started_at: datetime
    request_id: UUID
    text: str = Field(min_length=1, max_length=500)
    ask_genie: bool = False
    quantity: int = Field(default=1, strict=True, ge=1, le=100)


class ChoiceLine(Contract):
    dish_id: str = Field(min_length=1, max_length=16)
    quantity: int = Field(strict=True, ge=1, le=100)
    expected_unit_price_paise: int = Field(strict=True, ge=0)


class ChatChoose(Contract):
    expected_version: int = Field(strict=True, ge=1)
    items: list[ChoiceLine] = Field(max_length=20)

    @model_validator(mode="after")
    def unique_dishes(self):
        if len({item.dish_id for item in self.items}) != len(self.items):
            raise ValueError("Each dish may appear only once in your selection")
        return self


class ChoiceReady(Contract):
    expected_version: int = Field(strict=True, ge=1)
    ready: bool


class ChatStage(Contract):
    expected_version: int = Field(strict=True, ge=1)
    expected_cart_version: int = Field(strict=True, ge=0)
    expected_total_paise: int = Field(strict=True, gt=0)
    authorize_group_budget: bool = Field(default=False, strict=True)


class ChatPerson(Contract):
    user_id: UUID
    items: list[ChatSelection]
    confirmed: bool
    total_paise: int
    share_paise: int
    budget_paise: int | None


class ChatView(Contract):
    version: int
    started_at: datetime
    messages: list[ChatMessage]
    people: list[ChatPerson]
    group_budget_paise: int
    total_paise: int
    restaurant_id: str | None
    all_confirmed: bool
    profiles_current: bool
    status: Literal["OPEN", "STAGED", "CLOSED"]
    placed_at: datetime | None = None
