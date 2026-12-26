import json
from dataclasses import dataclass
from typing import Literal

from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableLambda
from langsmith import tracing_context
from pydantic import Field, ValidationError

from backend.auth.schemas import AllergenCode, Diet
from backend.catalogue.categories import MealType
from backend.config import get_settings
from backend.genie.intents import Contract, Money, Quantity
from backend.genie.mcp_client import ToolSpec
from backend.genie.providers.base import ModelError
from backend.genie.providers.factory import open_model_session
from backend.genie.providers.schema import (
    GROQ_STRICT_JSON_MODELS,
    provider_schema,
    strict_provider_schema,
)
from backend.genie.schemas import UsageMetrics
from backend.genie.semantic_interpreter import SemanticRequest


class FoodRequest(Contract):
    query: str | None = Field(max_length=120)
    cuisine: str | None = Field(max_length=100)
    restaurant_name: str | None = Field(max_length=160)
    quantity: Quantity | None

    meal_type: MealType | None = None

    appetite: Literal["light", "regular", "filling"] | None = None

    spice_preference: Literal["mild", "medium", "spicy", "less_spicy", "more_spicy"] | None = None


class RequestLimits(Contract):
    diet: Diet | None
    allergens: list[AllergenCode] = Field(max_length=32)
    budget: Money | None
    max_price: Money | None

    max_eta_minutes: int | None = Field(strict=True, gt=0, le=240)

    min_rating: float | None = Field(default=None, ge=0, le=5)

    ranking: Literal["relevance", "nearest", "rating", "price", "eta"] | None = None


class SemanticGoal(Contract):
    goal: Literal[
        "discover_food",
        "prepare_order",
        "add_food",
        "view_menu",
        "view_cart",
        "edit_cart",
        "preview_checkout",
        "track_order",
        "cancel_order",
        "order_history",
        "view_preferences",
        "change_preferences",
        "select_option",
        "clarify",
        "help",
        "out_of_scope",
    ]

    food: FoodRequest | None
    constraints: RequestLimits

    target: str | None = Field(default=None, max_length=160)

    edit: (
        Literal[
            "set_quantity",
            "increase_quantity",
            "decrease_quantity",
            "remove",
            "replace",
            "clear",
        ]
        | None
    ) = None

    quantity: Quantity | None = None
    ordinal: int | None = Field(default=None, strict=True, ge=1, le=100)

    selection: Literal[
        "unspecified",
        "delegated",
        "user_selection",
    ] = "unspecified"

    clarification_reason: (
        Literal[
            "food_choice",
            "cuisine",
            "quantity",
            "budget",
            "delivery_time",
            "diet",
            "allergen_conflict",
            "restaurant",
            "ambiguous_reference",
            "unrepresentable_condition",
            "unspecified",
        ]
        | None
    ) = None


class SemanticIntent(Contract):
    """Interpreted customer goals, never execution authorization."""

    goals: list[SemanticGoal] = Field(min_length=1, max_length=6)


@dataclass(frozen=True)
class IntentInterpretation:
    intent: SemanticIntent | None
    usage: UsageMetrics
    model_invocations: int
    error_code: str | None = None

    @property
    def ok(self):
        return self.intent is not None and self.error_code is None


SYSTEM_PROMPT = """
Extract what the customer wants from the current message.

Return semantic goals and parameters, not execution instructions.

- Use prepare_order for an ordering request, including finding,
  choosing, adding and previewing food as part of one objective.
- Use discover_food for recommendations and uncertain food preferences.
- Use add_food when the customer wants food added without checkout.
- Use multiple goals only for distinct customer objectives.
- Never generate a separate discovery goal merely because an order
  will require searching.
- Extract the requested cuisine, dish name, restaurant and quantity.
- Quantities expressed in words must become integers.
- Extract every explicit allergen exclusion.
- Extract total budget, per-item limit and delivery deadline.
- Exact prices, price ranges, minimum prices and approximate prices are valid
  food discovery constraints, not missing budgets. The application parses those
  comparisons directly from the original message. Do not put amounts or price
  phrases in the food query. Return a discovery or ordering goal as requested.
- For example, "find something for exactly 600 rupees" is discover_food with
  an unspecified dish, not clarify; exact prices alone need no further budget.
- Extract only the requirements expressed in the current request.
- Unknown scalar values must be null. Unknown allergen lists are empty.
- For food requests, provide a food object.
- Do not invent food details or eligibility conclusions.
- Preserve negation, conditional requests and explicit delegation.
- Never authorize actual order placement.
- Missing budget or unknown catalogue availability is not a reason to clarify.
- For ordering requests with unspecified food, extract the order goal and quantity;
  the application will search and decide whether a choice is needed.
- Use clarify only if essential meaning cannot be interpreted safely.

References to my allergens or my allergies mean saved profile exclusions.
Do not request that the customer repeat those saved exclusions.
Extract the food goal normally.
The application applies saved profile restrictions separately.
The application decides which tools and workflows to execute.
""".strip()


async def interpret_intent(request: SemanticRequest, *, model_factory=None):
    settings = get_settings()
    groq_structured = (
        settings.genie_model_provider == "groq"
        and settings.genie_model_name in GROQ_STRICT_JSON_MODELS
    )

    structured = settings.genie_model_provider == "ollama" or groq_structured
    factory = model_factory or open_model_session

    schema = (
        strict_provider_schema(SemanticIntent.model_json_schema())
        if groq_structured
        else provider_schema(SemanticIntent.model_json_schema())
    )

    specification = ToolSpec(
        name="submit_customer_intent",
        description="Extract customer goals and parameters only.",
        input_schema=schema,
    )

    instructions = SYSTEM_PROMPT + (
        "\nReturn one JSON object matching the schema. "
        "Use unspecified for selection when no selection was requested."
        if structured
        else "\nCall submit_customer_intent exactly once."
    )

    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", "{instructions}"),
            ("human", "{request_json}"),
        ]
    ).partial(instructions=instructions)

    async def invoke(prompt_value):
        messages = prompt_value.to_messages()

        usage = UsageMetrics()
        invocations = 0

        options = {
            "system_prompt": messages[0].content,
            "user_prompt": messages[1].content,
            "tools": [specification],
        }

        if structured:
            options["tools"] = []
            options["reasoning_effort"] = "low" if groq_structured else "none"
            options["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "customer_intent",
                    "schema": schema,
                    **({"strict": True} if groq_structured else {}),
                },
            }

        try:
            async with factory(**options) as model:
                invocations += 1

                try:
                    reply = await model.next_reply()
                finally:
                    usage = model.usage()

            if structured and reply.text and not reply.calls:
                intent = SemanticIntent.model_validate(json.loads(reply.text))

            elif (
                not structured
                and len(reply.calls) == 1
                and reply.calls[0].name == specification.name
            ):
                intent = SemanticIntent.model_validate(reply.calls[0].arguments)

            else:
                return IntentInterpretation(None, usage, invocations, "INVALID_INTENT_RESPONSE")

        except ModelError as error:
            return IntentInterpretation(None, usage, invocations, error.code)

        except (ValidationError, ValueError, TypeError):
            return IntentInterpretation(None, usage, invocations, "INVALID_SEMANTIC_INTENT")

        return IntentInterpretation(intent, usage, invocations)

    with tracing_context(enabled=False):
        return await (prompt | RunnableLambda(invoke)).ainvoke(
            {
                "request_json": request.model_dump_json(
                    exclude={"profile", "current_constraints"},
                    exclude_none=True,
                ),
            }
        )
