"""Normalize human-entered labels, never resource IDs or authorization tokens.

Spelling corrections are explicit, unambiguous aliases, not fuzzy guesses.
Unknown allergy labels survive normalization so the policy can fail closed.
"""

import re
import unicodedata


def label_key(value: str) -> str:
    return re.sub(r"[\s_-]+", "_", unicodedata.normalize("NFKC", value).strip().casefold())


ALLERGEN_ALIASES = {
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "ground_nut": "peanut",
    "ground_nuts": "peanut",
    "pea_nut": "peanut",
    "pea_nuts": "peanut",
    "peenut": "peanut",
    "peenuts": "peanut",
    "peanutt": "peanut",
    "peant": "peanut",
    "penaut": "peanut",
    "penauts": "peanut",
    "peanust": "peanut",
    "milk": "dairy",
    "milk_products": "dairy",
    "dairy_products": "dairy",
    "dairry": "dairy",
    "diarry": "dairy",
    "diary": "dairy",
    "dary": "dairy",
    "eggs": "egg",
    "eggg": "egg",
    "egss": "egg",
    "tree_nuts": "tree_nut",
    "treenut": "tree_nut",
    "treenuts": "tree_nut",
    "soya": "soy",
    "soybean": "soy",
    "soybeans": "soy",
    "soy_bean": "soy",
    "soy_beans": "soy",
    "glutten": "gluten",
    "glutin": "gluten",
    "glutenn": "gluten",
    "shell_fish": "shellfish",
    "shell_fishes": "shellfish",
    "shellfishes": "shellfish",
    "shelfish": "shellfish",
    "shell_fsh": "shellfish",
}

DIET_ALIASES = {
    "veg": "veg",
    "vegetarian": "veg",
    "vegeterian": "veg",
    "vegitarian": "veg",
    "jain": "jain",
    "jain_vegetarian": "jain",
    "jain_veg": "jain",
    "eggetarian": "eggetarian",
    "eggeterian": "eggetarian",
    "egg_vegetarian": "eggetarian",
    "nonveg": "nonveg",
    "non_veg": "nonveg",
    "nonvegetarian": "nonveg",
    "non_vegetarian": "nonveg",
    "non_vegeterian": "nonveg",
}

CITY_ALIASES = {
    "bangalore": "Bengaluru",
    "banglore": "Bengaluru",
    "bengalore": "Bengaluru",
    "bengaluru": "Bengaluru",
    "chennai": "Chennai",
    "chennnai": "Chennai",
    "madras": "Chennai",
    "delhi": "Delhi",
    "new_delhi": "Delhi",
    "hyderabad": "Hyderabad",
    "hyderbad": "Hyderabad",
    "hydrabad": "Hyderabad",
    "mumbai": "Mumbai",
    "bombay": "Mumbai",
    "mumbay": "Mumbai",
    "pune": "Pune",
    "poona": "Pune",
}

CUISINE_ALIASES = {
    "biriyani": "biryani",
    "biriani": "biryani",
    "chineese": "chinese",
    "chines": "chinese",
    "dessert": "desserts",
    "deserts": "desserts",
    "northindian": "north indian",
    "southindian": "south indian",
    "sea_food": "seafood",
    "streetfood": "street food",
}

# Only explicit orthographic variants of food names. Neither ingredient
# substitution nor edit-distance matching is allowed.
FOOD_TOKEN_ALIASES = {
    "biriyani": "biryani",
    "biriani": "biryani",
    "briyani": "biryani",
    "panir": "paneer",
    "panner": "paneer",
    "chiken": "chicken",
    "dosai": "dosa",
    "schezuwan": "schezwan",
}


def normalize_allergen(value):
    if not isinstance(value, str):
        return value
    key = label_key(value)
    return ALLERGEN_ALIASES.get(key, key)


def normalize_diet(value):
    if not isinstance(value, str):
        return value
    key = label_key(value)
    return DIET_ALIASES.get(key, key)


def normalize_city(value):
    if not isinstance(value, str):
        return value
    # Preserve unknown labels for the real catalogue lookup; never guess a city.
    clean = " ".join(value.split())
    return CITY_ALIASES.get(label_key(clean), clean)


def normalize_cuisine(value: str) -> str:
    key = label_key(value)
    return CUISINE_ALIASES.get(key, key.replace("_", " "))


def normalize_sort(value):
    if not isinstance(value, str):
        return value
    key = label_key(value)
    return {
        "fastest": "eta",
        "cheapest": "price",
        "closest": "nearest",
        "personalised": "personalized",
        "highest_rated": "rating",
    }.get(key, key)


def normalize_search_name(value):
    if not isinstance(value, str):
        return value
    return " ".join(value.split())


def food_tokens(value: str) -> list[str]:
    tokens = re.findall(r"\w+", unicodedata.normalize("NFKC", value).casefold())
    return [FOOD_TOKEN_ALIASES.get(token, token) for token in tokens]
