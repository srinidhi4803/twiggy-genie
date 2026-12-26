from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from backend.cart.schemas import CartConstraints
from backend.catalogue.schemas import SearchFilters
from backend.genie.intents import IntentPlan
from backend.genie.plan_state import EntityOption, IntentExecution

TurnAction = Literal[
    "MESSAGE",
    "PREVIEW_CHECKOUT",
    "CONFIRM_CHECKOUT",
    "CONFIRM_HIGH_VALUE",
    "DECLINE_CHECKOUT",
]

EventType = Literal[
    "turn_started",
    "tool_started",
    "tool_completed",
    "tool_failed",
    "clarification_requested",
    "checkout_preview",
    "confirmation_required",
    "order_placed",
    "assistant_message",
    "turn_completed",
    "turn_error",
    "turn_interrupted",
]


class TurnRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    client_request_id: UUID

    action: TurnAction = "MESSAGE"

    message: str | None = Field(
        default=None,
        min_length=1,
        max_length=4000,
    )

    target_checkout_id: UUID | None = None

    @model_validator(mode="after")
    def validate_action(self) -> Self:
        if self.action == "MESSAGE":
            if self.message is None:
                raise ValueError("A message is required")
        elif self.action == "PREVIEW_CHECKOUT":
            if self.message is not None or self.target_checkout_id is not None:
                raise ValueError(
                    "Checkout preview cannot include a message or confirmation reference"
                )
        else:
            if self.target_checkout_id is None:
                raise ValueError("A checkout reference is required")

            if self.message is not None:
                raise ValueError("Confirmation actions cannot include edits")

        return self


class PendingBudgetQuote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: IntentPlan
    option: EntityOption
    quantity: int = Field(ge=1, le=100)
    total_paise: int = Field(gt=0)
    proposed_budget: int = Field(gt=0, le=21_474_836)
    original_budget_paise: int = Field(gt=0)

    cart_version: int = Field(ge=0)
    profile_version: int
    source_turn_id: UUID
    expires_at: AwareDatetime


class PendingCartChange(BaseModel):
    approval_token: str = Field(repr=False, max_length=8192)
    source_turn_id: UUID
    allow_up_to_2000: bool
    preview_after: bool = False


class PendingAllergenClarification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_request: str = Field(repr=False, min_length=1, max_length=4000)
    source_turn_id: UUID
    cart_version: int = Field(ge=0)
    expires_at: AwareDatetime


class ConversationContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    constraints: CartConstraints | None = None
    intent_execution: IntentExecution | None = None
    pending_budget_quote: PendingBudgetQuote | None = None
    pending_cart_change: PendingCartChange | None = None
    pending_allergen_clarification: PendingAllergenClarification | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    last_search: SearchFilters | None = None

    last_candidate_ids: list[str] = Field(
        default_factory=list,
        max_length=100,
    )

    last_restaurant_id: str | None = None
    last_order_id: UUID | None = None
    cart_version: int | None = Field(default=None, ge=0)

    pending_clarification: str | None = Field(
        default=None,
        max_length=500,
    )


class UsageMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model_provider: str | None = Field(default=None, max_length=64)
    model_name: str | None = Field(default=None, max_length=160)

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cost_microusd: int | None = Field(default=None, ge=0)
