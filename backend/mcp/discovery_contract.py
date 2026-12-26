"""Describe the appropriate next discovery action without changing catalogue data.

This is an advisory MCP presentation contract, not a food-policy decision or
customer authorization. Older direct callers retain their complete search
results, stable IDs, counts and constraints.
"""

import re
from typing import Literal

from backend.catalogue.query_normalization import normalize_generic_filters
from backend.catalogue.schemas import SearchFilters, SearchResult

DiscoveryMode = Literal["unspecified", "browse", "delegated"]

CLARIFICATION_QUESTION = "What kind of food would you prefer: a snack, a full meal, or a dessert?"

# A set of purely generic words, not fuzzy matching of food or restaurant names.
# A named food/category/cuisine always takes precedence over this vocabulary.
VAGUE_WORDS = frozenset(
    {
        "a",
        "an",
        "anything",
        "best",
        "delicious",
        "dish",
        "dishes",
        "food",
        "for",
        "good",
        "great",
        "hungry",
        "i",
        "meal",
        "meals",
        "me",
        "nice",
        "option",
        "options",
        "please",
        "really",
        "recommend",
        "show",
        "some",
        "something",
        "tasty",
        "the",
        "today",
        "want",
        "yummy",
    }
)


class MCPDiscoveryResponse(SearchResult):
    next_action: Literal[
        "ASK_FOOD_PREFERENCE",
        "PRESENT_MATCHES",
        "NO_ELIGIBLE_MATCHES",
    ]
    clarification_question: str | None = None
    discovery_instruction: str


def is_vague_text(value: str | None) -> bool:
    if not value:
        return False
    tokens = set(re.findall(r"\w+", value.casefold()))
    return bool(tokens) and tokens <= VAGUE_WORDS


def has_selection_basis(filters: SearchFilters) -> bool:
    effective = normalize_generic_filters(filters)
    named_text = any(
        value and not is_vague_text(value) for value in (effective.query, effective.dish_query)
    )
    # Copying profile diet, allergy and budget restrictions, changing the sort
    # order, copying a quantity or choosing a result limit does not express a food preference.
    # Explicit browsing/delegation is handled separately by discovery_mode.
    # Personalized sorting is the sole exception: it is an explicit history-based request.
    return bool(
        named_text
        or effective.sort == "personalized"
        or effective.restaurant_id
        or effective.restaurant_name
        or effective.cuisine
        or effective.meal_type
        or effective.spice_min is not None
        or effective.spice_max is not None
        or effective.max_eta_minutes is not None
        or effective.max_price is not None
        or any(getattr(effective, field) is not None for field in (
            "min_total_paise", "max_total_paise", "min_unit_paise", "max_unit_paise"
        ))
        or effective.min_rating is not None
        or effective.min_dish_rating is not None
    )


def describe_discovery(
    result: SearchResult,
    filters: SearchFilters,
    mode: DiscoveryMode = "unspecified",
) -> MCPDiscoveryResponse:
    basis = has_selection_basis(filters)
    vague_text = any(is_vague_text(text) for text in (filters.query, filters.dish_query))
    if mode == "unspecified" and not basis and (result.matching_dish_count > 0 or vague_text):
        return MCPDiscoveryResponse(
            **result.model_dump(),
            next_action="ASK_FOOD_PREFERENCE",
            clarification_question=CLARIFICATION_QUESTION,
            discovery_instruction=(
                "STOP. This tool call has no specific food preference and no explicit "
                "browse or delegation mode. Respond with exactly the "
                "clarification_question and wait for their reply. Do not list candidates, "
                "ask a second question, call another tool, or modify the cart this turn. "
                "The search records are retained for direct catalogue-client compatibility; "
                "they are not selected recommendations. Never invent explicit delegation."
            ),
        )

    if result.matching_dish_count == 0:
        return MCPDiscoveryResponse(
            **result.model_dump(),
            next_action="NO_ELIGIBLE_MATCHES",
            discovery_instruction=(
                "Explain that no eligible match was found. Preserve the customer's hard "
                "restrictions and ask permission before suggesting a substitute."
            ),
        )

    return MCPDiscoveryResponse(
        **result.model_dump(),
        next_action="PRESENT_MATCHES",
        discovery_instruction=(
            "Use the eligible catalogue records to satisfy the stated preference or "
            "explicit discovery request. Do not add a substitute without agreement. "
            "Browsing does not authorize cart changes or checkout."
        ),
    )
