from collections.abc import Iterable
from dataclasses import dataclass

from backend.input_normalization import normalize_allergen, normalize_diet

DIET_COMPATIBILITY = {
    "veg": frozenset({"veg"}),
    "jain": frozenset({"veg"}),
    "eggetarian": frozenset({"veg", "egg"}),
    "nonveg": frozenset({"veg", "egg", "nonveg"}),
}

HIGH_VALUE_THRESHOLD_PAISE = 200_000


class PolicyViolation(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class EffectivePolicy:
    city: str
    allowed_veg_types: frozenset[str]
    require_jain: bool
    excluded_allergens: frozenset[str]
    budget_paise: int
    max_eta_minutes: int | None


def build_policy(
    *,
    city: str,
    profile_diet: str,
    profile_allergens: Iterable[str],
    profile_budget_paise: int,
    supported_allergens: Iterable[str],
    requested_diet: str | None = None,
    requested_allergens: Iterable[str] = (),
    requested_budget_paise: int | None = None,
    max_eta_minutes: int | None = None,
) -> EffectivePolicy:
    profile_diet = normalize_diet(profile_diet)
    requested_diet = normalize_diet(requested_diet)
    if profile_diet not in DIET_COMPATIBILITY or (
        requested_diet is not None and requested_diet not in DIET_COMPATIBILITY
    ):
        raise PolicyViolation("UNSUPPORTED_DIET", "Dietary restriction is not supported")

    allowed = DIET_COMPATIBILITY[profile_diet]

    if requested_diet is not None:
        allowed = allowed & DIET_COMPATIBILITY[requested_diet]

    excluded = frozenset(normalize_allergen(code) for code in profile_allergens) | frozenset(
        normalize_allergen(code) for code in requested_allergens
    )

    unsupported = excluded - frozenset(supported_allergens)

    if unsupported:
        raise PolicyViolation(
            "UNSUPPORTED_ALLERGEN",
            "Catalogue allergen coverage is insufficient for this restriction",
        )

    budget = profile_budget_paise

    if requested_budget_paise is not None:
        budget = min(budget, requested_budget_paise)

    if budget <= 0:
        raise PolicyViolation("INVALID_BUDGET", "Budget must be positive")

    if max_eta_minutes is not None and max_eta_minutes <= 0:
        raise PolicyViolation("INVALID_ETA", "Delivery deadline must be positive")

    return EffectivePolicy(
        city=city,
        allowed_veg_types=allowed,
        require_jain="jain" in (profile_diet, requested_diet),
        excluded_allergens=excluded,
        budget_paise=budget,
        max_eta_minutes=max_eta_minutes,
    )


def enforce_food_policy(
    policy: EffectivePolicy,
    *,
    restaurant_city: str,
    restaurant_open: bool,
    veg_type: str,
    jain_friendly: bool,
    allergens: Iterable[str],
) -> None:
    if restaurant_city != policy.city:
        raise PolicyViolation(
            "LOCATION_MISMATCH",
            "Restaurant is outside the delivery city",
        )

    if not restaurant_open:
        raise PolicyViolation(
            "RESTAURANT_CLOSED",
            "Restaurant is currently closed",
        )

    if veg_type not in policy.allowed_veg_types:
        raise PolicyViolation(
            "DIET_CONFLICT",
            "Dish does not satisfy dietary restrictions",
        )

    if policy.require_jain and not jain_friendly:
        raise PolicyViolation(
            "DIET_CONFLICT",
            "Dish is not Jain-compatible",
        )

    if policy.excluded_allergens.intersection(allergens):
        raise PolicyViolation(
            "ALLERGEN_CONFLICT",
            "Dish contains an excluded allergen",
        )


def enforce_budget(policy: EffectivePolicy, total_paise: int):
    if total_paise > policy.budget_paise:
        raise PolicyViolation(
            "BUDGET_EXCEEDED",
            "Order total exceeds the authorized budget",
        )


def enforce_eta(policy: EffectivePolicy, eta_minutes: int):
    if policy.max_eta_minutes is not None and eta_minutes > policy.max_eta_minutes:
        raise PolicyViolation(
            "DELIVERY_DEADLINE_EXCEEDED",
            "Estimated delivery exceeds the requested deadline",
        )


def requires_additional_approval(total_paise: int) -> bool:
    return total_paise > HIGH_VALUE_THRESHOLD_PAISE
