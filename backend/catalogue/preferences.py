"""Pure, bounded preference scoring; never determines food eligibility."""

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from backend.catalogue.categories import base_dish_name
from backend.input_normalization import normalize_cuisine

HISTORY_LIMIT = 50


@dataclass(frozen=True)
class HistoryItem:
    dish_id: str
    dish_name: str
    restaurant_id: str
    cuisine: str
    spice_level: int


@dataclass
class PreferenceHistory:
    order_count: int = 0
    dish_ids: Counter[str] = field(default_factory=Counter)
    names: Counter[str] = field(default_factory=Counter)
    restaurants: Counter[str] = field(default_factory=Counter)
    cuisines: Counter[str] = field(default_factory=Counter)
    spices: Counter[int] = field(default_factory=Counter)

    @classmethod
    def from_orders(cls, orders: Sequence[Sequence[HistoryItem]]):
        """Newest first. One vote per attribute per order, independent of quantity."""
        history = cls()
        for index, items in enumerate(orders[:HISTORY_LIMIT]):
            if not items:
                continue
            history.order_count += 1
            weight = max(1, 5 - index // 10)
            votes = (
                (history.dish_ids, {item.dish_id for item in items}),
                (history.names, {base_dish_name(item.dish_name) for item in items}),
                (history.restaurants, {item.restaurant_id for item in items}),
                (history.cuisines, {normalize_cuisine(item.cuisine) for item in items}),
                (history.spices, {item.spice_level for item in items}),
            )
            for counts, values in votes:
                for value in values:
                    counts[value] += weight
        return history

    @staticmethod
    def _points(counts, key, maximum):
        count = counts.get(key, 0)
        return max(1, maximum * count // max(counts.values())) if count else 0

    def score(self, item: HistoryItem) -> tuple[int, tuple[str, ...]]:
        exact = self._points(self.dish_ids, item.dish_id, 40)
        name = self._points(self.names, base_dish_name(item.dish_name), 22)
        restaurant = self._points(self.restaurants, item.restaurant_id, 18)
        cuisine = self._points(self.cuisines, normalize_cuisine(item.cuisine), 12)
        spice = self._points(self.spices, item.spice_level, 8)
        reasons = []
        if exact:
            reasons.append("Previously ordered this dish")
        elif name:
            reasons.append("Similar dish in your order history")
        if restaurant:
            reasons.append("Restaurant in your order history")
        if cuisine:
            reasons.append("Cuisine in your order history")
        if spice:
            reasons.append("Spice level in your order history")
        return exact + name + restaurant + cuisine + spice, tuple(reasons)


def rank_items(
    history: PreferenceHistory, items: Iterable[HistoryItem]
) -> list[tuple[str, int, tuple[str, ...]]]:
    """Stable rerank of the supplied eligible candidates; ties keep baseline order."""
    scored = [(item.dish_id, *history.score(item)) for item in items]
    return sorted(scored, key=lambda item: -item[1])
