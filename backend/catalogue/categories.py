import re
from typing import Annotated, Literal

from pydantic import BeforeValidator

from backend.input_normalization import label_key

MEAL_SPELLING_ALIASES = {
    "breakfest": "breakfast",
    "breakfasst": "breakfast",
    "dinnner": "dinner",
    "desssert": "dessert",
    "snaks": "snack",
}


def normalize_meal_type(value):
    if not isinstance(value, str):
        return value
    key = label_key(value).replace("_", " ")
    if key in {"desert", "diner", "break fast"}:
        return {"desert": "dessert", "diner": "dinner", "break fast": "breakfast"}[key]
    return CATEGORY_ALIASES.get(key, MEAL_SPELLING_ALIASES.get(key, key))


MealType = Annotated[
    Literal["breakfast", "lunch", "dinner", "snack", "dessert"],
    BeforeValidator(normalize_meal_type),
]

BREAKFAST = frozenset(
    {
        "aloo paratha",
        "chole bhature",
        "idli sambar",
        "lemon rice",
        "masala dosa",
        "medu vada",
        "millet khichdi",
        "mysore masala dosa",
        "rava upma",
        "sprouts chaat",
    }
)

MAIN_MEALS = frozenset(
    {
        "aloo paratha",
        "butter chicken",
        "chettinad chicken",
        "chicken kathi roll",
        "chilli paneer",
        "chole bhature",
        "crab masala",
        "dal makhani",
        "egg biryani",
        "egg fried rice",
        "fish fry",
        "grilled chicken bowl",
        "hyderabadi chicken biryani",
        "idli sambar",
        "jeera rice",
        "kadai paneer",
        "kung pao chicken",
        "lemon rice",
        "masala dosa",
        "millet khichdi",
        "mutton biryani",
        "mysore masala dosa",
        "paneer biryani",
        "paneer butter masala",
        "paneer tikka salad",
        "pav bhaji",
        "prawn curry",
        "quinoa salad",
        "rogan josh",
        "schezwan fried rice",
        "sprouts chaat",
        "veg dum biryani",
        "veg hakka noodles",
        "veg manchurian",
        "veg thali",
    }
)

SNACKS = frozenset(
    {
        "bhel puri",
        "chicken kathi roll",
        "chilli paneer",
        "dabeli",
        "fish fry",
        "medu vada",
        "paneer tikka salad",
        "pani puri",
        "pav bhaji",
        "peanut chikki",
        "quinoa salad",
        "sprouts chaat",
        "vada pav",
        "veg manchurian",
    }
)

DESSERTS = frozenset(
    {
        "chocolate brownie",
        "fruit custard",
        "gulab jamun",
        "rasmalai",
        "peanut chikki",
    }
)

MEAL_CATEGORIES = {
    "breakfast": BREAKFAST,
    "lunch": MAIN_MEALS,
    "dinner": MAIN_MEALS,
    "snack": SNACKS,
    "dessert": DESSERTS,
}

CATEGORY_ALIASES: dict[str, MealType] = {
    "breakfast": "breakfast",
    "lunch": "lunch",
    "dinner": "dinner",
    "snack": "snack",
    "snacks": "snack",
    "dessert": "dessert",
    "desserts": "dessert",
    "tiffin": "breakfast",
    "tiffins": "breakfast",
    "morning tiffin": "breakfast",
    "nashta": "breakfast",
    "nasta": "breakfast",
    "morning meal": "breakfast",
    "brunch": "breakfast",
    "midday meal": "lunch",
    "noon meal": "lunch",
    "afternoon meal": "lunch",
    "supper": "dinner",
    "evening meal": "dinner",
    "night meal": "dinner",
    "quick bite": "snack",
    "quick bites": "snack",
    "light snack": "snack",
    "tea time": "snack",
    "evening snack": "snack",
    "evening snacks": "snack",
    "sweets": "dessert",
    "sweet dish": "dessert",
    "sweet dishes": "dessert",
    "sweet treat": "dessert",
    "sweet treats": "dessert",
    "something sweet": "dessert",
    "after dinner dessert": "dessert",
}


MEAL_TYPE_PATTERN = re.compile(
    r"(?<!\w)(?:"
    + "|".join(
        r"[\s-]+".join(re.escape(word) for word in alias.split())
        for alias in sorted(CATEGORY_ALIASES, key=len, reverse=True)
    )
    + r")(?!\w)",
    re.IGNORECASE,
)


def base_dish_name(name: str) -> str:
    value = re.sub(r"(?:\s*\([^)]*\)\s*)+$", "", name.casefold())
    return " ".join(value.split())


def meal_type_from_query(query: str | None) -> MealType | None:
    normalized = re.sub(r"[\s-]+", " ", (query or "").casefold()).strip()
    return CATEGORY_ALIASES.get(normalized)


def dish_matches_meal_type(name: str, meal_type: MealType) -> bool:
    return base_dish_name(name) in MEAL_CATEGORIES[meal_type]
