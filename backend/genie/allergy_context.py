"""Resolve an explicit personal-allergen reference without trusting model guesses."""

import re

from backend.input_normalization import normalize_allergen

REFERENCE = re.compile(
    r"\b(?:without|no|avoid|exclude|free\s+(?:of|from))\s+"
    r"(?:(?:all\s+(?:of\s+)?)?my\s+(?:(?:saved|known|recorded)\s+)?"
    r"(?:allergens?|allergy|allergies)"
    r"|(?:the\s+)?(?:allergens?|allergy|allergies)\s+in\s+my\s+profile"
    r"|(?:anything|whatever)\s+(?:that\s+)?i(?:\s+am|'m)\s+allergic\s+to)\b",
    re.IGNORECASE,
)

ANSWER_PREFIX = re.compile(
    r"^(?:(?:i\s+am|i'm)\s+allergic\s+to\s+"
    r"|my\s+allerg(?:y\s+is|ies\s+are)\s+"
    r"|(?:please\s+)?(?:avoid|exclude|without|no)\s+"
    r"|(?:allergy|allergies|allergens?)\s*:\s*)",
    re.IGNORECASE,
)

NO_ALLERGIES = {
    "none",
    "no allergies",
    "no known allergies",
    "i have no allergies",
    "i do not have any allergies",
    "i don't have any allergies",
    "i am not allergic to anything",
    "i'm not allergic to anything",
}

CANCEL_REQUEST = {"cancel", "cancel request", "forget it", "start over", "never mind"}
QUESTION = (
    "Which ingredient or allergen should I exclude? "
    "Tell me its name, or say you have no allergies if that is correct."
)


def normalized_answer(message: str) -> str:
    return " ".join(message.casefold().replace("\u2019", "'").split()).rstrip(".!?")


def parse_allergy_answer(message: str, supported: set[str]) -> list[str] | None:
    """Accept only complete, explicit replies; never discard an unknown allergen."""
    value = normalized_answer(message)
    if value in NO_ALLERGIES:
        return []

    value = ANSWER_PREFIX.sub("", value, count=1)
    value = re.sub(r"(?:,\s*)?\s+please$", "", value)
    parts = re.split(r"\s*(?:,\s*(?:and\s+)?|\band\b|/|;)\s*", value)
    if not parts or any(not part for part in parts):
        return None

    result = {normalize_allergen(part) for part in parts}
    return sorted(result) if result and result <= supported else None


def replace_personal_reference(message: str, allergens: list[str]) -> str:
    """Replace only the exclusion reference; preserve all other customer words."""
    replacement = "without " + ", ".join(allergens) if allergens else ""
    return REFERENCE.sub(lambda _: replacement, message).strip()
