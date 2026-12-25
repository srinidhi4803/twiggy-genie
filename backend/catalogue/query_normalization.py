"""Translate only fully recognized generic discovery phrases into hard filters.

Unknown words, named foods, and named restaurants are never discarded.
The same normalization is shared by public search, menu and the Genie backend.
"""

import re

from backend.auth.schemas import ALLERGEN_ALIASES
from backend.catalogue.categories import CATEGORY_ALIASES, MEAL_SPELLING_ALIASES
from backend.catalogue.schemas import SearchFilters
from backend.input_normalization import DIET_ALIASES

DIET_STRENGTH = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}
# An unrestricted nonveg profile does not require a meat dish.
DIET_WORDS = {
    alias.replace("_", " "): diet
    for alias, diet in DIET_ALIASES.items()
    if diet != "nonveg"
}
ALLERGEN_WORDS = {
    code.replace("_", " "): code
    for code in ("peanut", "tree_nut", "dairy", "egg", "soy", "gluten", "shellfish")
}
ALLERGEN_WORDS.update({alias.replace("_", " "): code for alias, code in ALLERGEN_ALIASES.items()})

# Longest phrase first: "after dinner dessert" is a dessert rather than dinner.
PHRASES = {
    **{
        alias: ("meal_type", value)
        for alias, value in (CATEGORY_ALIASES | MEAL_SPELLING_ALIASES).items()
    },
    **{alias: ("diet", value) for alias, value in DIET_WORDS.items()},
    "spicy": ("spice_min", 4),
    "spicey": ("spice_min", 4),
    "spciy": ("spice_min", 4),
    "very spicey": ("spice_min", 5),
    "very spciy": ("spice_min", 5),
    "very spicy": ("spice_min", 5),
}
for word, code in ALLERGEN_WORDS.items():
    for phrase in (f"no {word}", f"without {word}", f"{word} free", f"allergic to {word}"):
        PHRASES[phrase] = ("allergen", code)

FILLERS = frozenset(
    {"something", "food", "foods", "meal", "meals", "dish", "dishes", "options", "and"}
)
PHRASE_ORDER = sorted(PHRASES, key=lambda phrase: (-len(phrase.split()), -len(phrase), phrase))


def parse_generic_query(query):
    if not query:
        return None
    # Limit the grammar to plain words, spaces, hyphens and underscores.
    # Punctuation/other syntax may be meaningful in a literal search.
    if not re.fullmatch(r"[\w\s-]+", query):
        return None
    remaining = re.sub(r"[\s_-]+", " ", query.casefold()).strip()
    updates = {}
    allergens = set()
    while remaining:
        for phrase in PHRASE_ORDER:
            if remaining == phrase or remaining.startswith(phrase + " "):
                key, value = PHRASES[phrase]
                if key == "allergen":
                    allergens.add(value)
                elif key == "diet":
                    previous = updates.get(key, "nonveg")
                    updates[key] = max((previous, value), key=DIET_STRENGTH.__getitem__)
                elif key == "spice_min":
                    updates[key] = max(updates.get(key, 0), value)
                elif key in updates and updates[key] != value:
                    return None  # Conflicting categories: retain the literal query.
                else:
                    updates[key] = value
                remaining = remaining[len(phrase) :].strip()
                break
        else:
            word, _, tail = remaining.partition(" ")
            if word not in FILLERS:
                return None
            remaining = tail
    if allergens:
        updates["allergens"] = sorted(allergens)
    return updates or None


def normalize_generic_filters(filters: SearchFilters) -> SearchFilters:
    """Preserve named searches and intersect, never relax, recognized restrictions."""
    updates = {}
    for field in ("query", "dish_query"):
        generic = parse_generic_query(getattr(filters, field))
        if generic is None:
            continue
        current_meal = updates.get("meal_type", filters.meal_type)
        meal = generic.get("meal_type")
        if current_meal is not None and meal is not None and current_meal != meal:
            continue  # Keep conflicting literal filter rather than broaden results.
        if meal is not None:
            updates["meal_type"] = meal
        if "diet" in generic:
            current = updates.get("diet", filters.diet) or "nonveg"
            updates["diet"] = max((current, generic["diet"]), key=DIET_STRENGTH.__getitem__)
        if "allergens" in generic:
            current = updates.get("allergens", filters.allergens)
            updates["allergens"] = sorted(set(current) | set(generic["allergens"]))
        if "spice_min" in generic:
            current = updates.get("spice_min", filters.spice_min)
            updates["spice_min"] = max(current or 0, generic["spice_min"])
        updates[field] = None
    # If a generic spice minimum conflicts with an explicit maximum, keeping
    # both constraints yields no candidates; never widen the requested range.
    return filters.model_copy(update=updates) if updates else filters
