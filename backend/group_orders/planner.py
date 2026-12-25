"""Pure deterministic group selection over eligible offers only."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Offer:
    restaurant_id: str
    dish_id: str
    total_paise: int
    eta_minutes: int
    rating: float


@dataclass(frozen=True)
class Selection:
    restaurant_id: str
    offers: tuple[Offer, ...]
    shares_paise: tuple[int, ...]

    @property
    def total_paise(self):
        return sum(offer.total_paise for offer in self.offers)

    @property
    def eta_minutes(self):
        return max(offer.eta_minutes for offer in self.offers)


def split_bill(costs: Sequence[int], mode: str) -> tuple[int, ...]:
    """Exact integer-paise shares; equal split allocates remainder in input order."""
    if not costs or any(cost < 0 for cost in costs):
        raise ValueError("Invalid group costs")
    if mode == "by_item":
        return tuple(costs)
    if mode != "equal":
        raise ValueError("Invalid split mode")
    quotient, remainder = divmod(sum(costs), len(costs))
    return tuple(quotient + (index < remainder) for index in range(len(costs)))


def choose_plan(
    offers: Mapping[str, Sequence[Offer]],
    ceilings: Mapping[str, int | None],
    *,
    budget_paise: int,
    split_mode: str,
) -> Selection | None:
    """Find the minimum-cost feasible complete assignment at one restaurant.

    Each participant receives one dish with their requested number of servings.
    Additive costs and independent choices mean the cheapest valid offer for
    each participant minimizes total at that restaurant. Equal shares are
    monotone in the total; therefore higher-cost combinations cannot rescue
    an infeasible equal-share cap.
    """
    if not offers or any(not values for values in offers.values()):
        return None

    per_person = []
    for participant, choices in offers.items():
        best = {}
        limit = ceilings[participant]
        for offer in choices:
            if limit is not None and offer.total_paise > limit:
                continue
            key = (offer.total_paise, offer.eta_minutes, -offer.rating, offer.dish_id)
            previous = best.get(offer.restaurant_id)
            if previous is None or key < previous[0]:
                best[offer.restaurant_id] = (key, offer)
        if not best:
            return None
        per_person.append(best)

    shared_restaurants = set(per_person[0]).intersection(*(set(row) for row in per_person[1:]))
    feasible = []
    for restaurant_id in sorted(shared_restaurants):
        selected = tuple(row[restaurant_id][1] for row in per_person)
        shares = split_bill([offer.total_paise for offer in selected], split_mode)
        plan = Selection(restaurant_id, selected, shares)
        if plan.total_paise > budget_paise:
            continue
        if any(
            ceilings[participant] is not None and share > ceilings[participant]
            for participant, share in zip(offers, shares, strict=True)
        ):
            continue
        feasible.append(plan)

    return min(
        feasible,
        key=lambda plan: (
            plan.total_paise,
            plan.eta_minutes,
            -sum(offer.rating for offer in plan.offers),
            plan.restaurant_id,
            tuple(offer.dish_id for offer in plan.offers),
        ),
        default=None,
    )
