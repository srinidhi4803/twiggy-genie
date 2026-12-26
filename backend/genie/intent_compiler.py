import re
from dataclasses import replace

from backend.catalogue.categories import (
    MEAL_TYPE_PATTERN,
    meal_type_from_query,
)
from backend.genie.intent_authority import (
    COMMANDS,
    CONDITIONAL,
    DELEGATION,
    DIET_PATTERN,
    LIMIT_PATTERN,
    NEGATED_COMMAND,
    QUANTITY_PATTERN,
    SERVINGS_PATTERN,
    allergen_vocabulary,
    authorize_semantic_plan,
    numeric_value,
    reject,
)
from backend.genie.intent_resolver import normalize_message
from backend.genie.intents import IntentPlan
from backend.genie.price_constraints import price_comparisons

FOOD_GOALS = {
    "discover_food",
    "prepare_order",
    "add_food",
    "view_menu",
}

GENERIC_WORDS = {
    "a",
    "an",
    "the",
    "some",
    "something",
    "anything",
    "meal",
    "meals",
    "food",
    "dish",
    "dishes",
    "lunch",
    "dinner",
    "breakfast",
    "snack",
    "nice",
    "good",
    "best",
    "light",
    "filling",
    "veg",
    "vegetarian",
    "nonveg",
    "jain",
    "spicy",
    "mild",
    "nearby",
}

READ_ONLY_GOALS = {
    "view_cart": "cart.view",
    "view_preferences": "preferences.view",
    "help": "conversation.help",
    "out_of_scope": "conversation.out_of_scope",
}

RECOMMENDATION_REQUEST = re.compile(
    r"^(?:please\s+)?(?:find|recommend|suggest|show|search|"
    r"what|which|how|is|are|can you recommend|could you suggest)\b"
    r"|\b(?:want to know|would like to know)\b"
)

DESIRE_REQUEST = re.compile(
    r"^(?:please\s+)?(?:get me|bring me|give me|"
    r"i want|i would like|i'd like|i need)\b"
)

DIRECT_FOOD_REQUEST = re.compile(r"^(?:please\s+)?(?:get me|bring me|give me)\b")

MEAL_REFERENCE = re.compile(
    r"\b(?:breakfast|lunch|dinner|snacks?|desserts?|"
    r"meals?|food|dishes?)\b"
)

INFORMATION_REQUEST = re.compile(
    r"\b(?:options|recommendations?|suggestions?|menu|"
    r"list|information|details)\b"
)

CHECKOUT_REQUEST = re.compile(
    r"\b(?:prepare|review|preview|show)\s+"
    r"(?:my\s+|the\s+)?checkout\b"
)


def tokens(value):
    return re.findall(r"\w+", (value or "").casefold())


def stem(value):
    return value.removesuffix("s") if len(value) > 3 else value


def grounded(value, message):
    if not value:
        return True

    phrase = [stem(word) for word in tokens(value)]
    actual = [stem(word) for word in tokens(message)]

    return bool(phrase) and any(
        actual[index : index + len(phrase)] == phrase for index in range(len(actual))
    )


def normalize_query(food, *, allergen_codes=()):
    if food is None or not food.query:
        return None

    if DELEGATION.fullmatch(normalize_message(food.query)):
        return None

    # A generic food request may contain category and constraint
    # language rather than a literal dish name. Remove recognized
    # modifiers only when deciding whether a specific dish exists.
    residual = normalize_message(food.query)
    try:
        price_bounds, residual = price_comparisons(residual)
    except ValueError:
        price_bounds = {}
    cleaned_price_query = re.sub(r"\b(?:for|costing|priced at)\s*$", "", residual).strip()
    if price_bounds:
        residual = cleaned_price_query

    vocabulary = allergen_vocabulary(allergen_codes)

    if vocabulary:
        terms = "|".join(re.escape(term) for term in sorted(vocabulary, key=len, reverse=True))
        item = rf"(?:{terms})\b"
        separator = r"\s*(?:,\s*(?:and\s+)?|(?:and|or)\s+|/\s*)"

        exclusion = (
            r"\b(?:without|no|avoid|exclude|allergic to|allergy to|"
            r"free of|free from)\s+"
            rf"{item}(?:{separator}{item})*"
        )

        residual = re.sub(exclusion, " ", residual)
        residual = re.sub(
            rf"\b{item}(?:[- ]free|\s+allergy)\b",
            " ",
            residual,
        )

    residual = LIMIT_PATTERN.sub(" ", residual)
    residual = DIET_PATTERN.sub(" ", residual)
    residual = MEAL_TYPE_PATTERN.sub(" ", residual)

    query_words = set(tokens(residual))

    ignored = (
        GENERIC_WORDS
        | set(tokens(food.cuisine))
        | {"option", "options", "recommendation", "recommendations"}
    )

    if price_bounds:
        ignored |= {"for", "find", "show", "me", "please", "costing", "priced", "at"}

    if not query_words.difference(ignored):
        return None

    return cleaned_price_query if price_bounds else food.query


def compile_customer_intent(
    message,
    intent,
    profile,
    current_constraints,
    supported_allergens,
):
    value = normalize_message(message)
    goals = intent.goals
    try:
        price_bounds, quantity_text = price_comparisons(value)
    except ValueError:
        return reject("Please specify a valid monetary price or range.")

    commands = set(COMMANDS.findall(value))

    if re.match(
        r"^(?:please\s+)?order\s+"
        r"(?:status|history|number|id|tracking|total)\b",
        value,
    ):
        commands.discard("order")

    forbidden = set(NEGATED_COMMAND.findall(value))

    def authorize(plan, *, order_intent=False, automatic=False):
        result = authorize_semantic_plan(
            message,
            IntentPlan.model_validate(plan),
            profile,
            current_constraints,
            supported_allergens,
            trusted_order_intent=order_intent,
        )

        return replace(
            result,
            delegated_selection=automatic and result.ok,
        )

    if len(goals) == 1:
        goal = goals[0]

        if goal.goal in READ_ONLY_GOALS:
            return authorize(
                {
                    "steps": [
                        {
                            "id": "action",
                            "action": {
                                "kind": READ_ONLY_GOALS[goal.goal],
                            },
                        }
                    ],
                }
            )

        if goal.goal == "clarify":
            return authorize(
                {
                    "steps": [
                        {
                            "id": "clarify",
                            "action": {
                                "kind": "conversation.clarify",
                                "reason": (goal.clarification_reason or "unspecified"),
                                "question": "Could you clarify your request?",
                            },
                        }
                    ],
                }
            )

    food_goals = [goal for goal in goals if goal.goal in FOOD_GOALS]

    if len(food_goals) != 1 or any(
        goal.goal not in FOOD_GOALS | {"preview_checkout"} for goal in goals
    ):
        return reject("Could you clarify which food or cart action you would like me to perform?")

    goal = food_goals[0]
    food = goal.food

    query = normalize_query(
        food,
        allergen_codes=set(supported_allergens) | set(profile.allergens),
    )
    cuisine = food.cuisine if food else None
    restaurant = food.restaurant_name if food else None

    category_text = value

    # Restaurant names are not meal-category requests.
    if restaurant:
        category_text = re.sub(
            rf"(?<!\w){re.escape(restaurant.casefold())}(?!\w)",
            " ",
            category_text,
        )

    matches = list(MEAL_TYPE_PATTERN.finditer(category_text))

    categories = {meal_type_from_query(match.group()) for match in matches}

    query_category = meal_type_from_query(query)

    if not all(grounded(item, value) for item in (cuisine, restaurant)) or (
        not grounded(query, value) and (query_category is None or query_category not in categories)
    ):
        return reject("Which dish, cuisine or restaurant did you mean?")

    if len(categories) > 1:
        return reject("Which meal category would you like first?")

    meal_type = next(iter(categories), None)

    if any(
        re.search(
            r"\b(?:no|not|without|avoid|skip)\s+(?:(?:a|an|any|the)\s+)?$",
            category_text[: match.start()],
        )
        for match in matches
    ):
        return reject("Which type of food would you prefer?")

    if query_category is not None:
        query = None

    if query and meal_type in {"breakfast", "lunch", "dinner"}:
        meal_type = None

    portions = [numeric_value(match.group(1)) for match in QUANTITY_PATTERN.finditer(quantity_text)]

    if not portions:
        serving = SERVINGS_PATTERN.search(quantity_text)

        if serving is not None:
            portions.append(numeric_value(serving.group(1)))

    if len(set(portions)) > 1:
        return reject("How many portions would you like?")

    quantity = portions[0] if portions else 1
    proposed_quantity = food.quantity if food else goal.quantity

    if not portions and proposed_quantity not in {None, 1}:
        return reject("How many portions would you like?")

    if not 1 <= quantity <= 100:
        return reject("Please specify a quantity between 1 and 100.")

    # Model-proposed diet and allergens are not authorization.
    # The existing authority reconstructs them independently.
    limits = goal.constraints

    constraints = {
        "budget": limits.budget,
        "max_price": limits.max_price,
        "max_eta_minutes": limits.max_eta_minutes,
        "min_rating": limits.min_rating,
        "ranking": "rating",
    }

    if re.search(r"\b(?:not|less)\s+spicy\b", value):
        constraints["spice_max"] = 2

    elif food and food.spice_preference == "spicy" and "spicy" in tokens(value):
        constraints["spice_min"] = 3

    elif food and food.spice_preference == "mild" and "mild" in tokens(value):
        constraints["spice_max"] = 2

    explicit_order = "order" in commands
    explicit_add = "add" in commands

    has_food = bool(query or cuisine or restaurant or meal_type)

    direct_food_order = bool(
        DIRECT_FOOD_REQUEST.search(value)
        and MEAL_REFERENCE.search(value)
        and not INFORMATION_REQUEST.search(value)
    )

    implicit_order = (
        goal.goal != "view_menu"
        and not RECOMMENDATION_REQUEST.search(value)
        and not (DIRECT_FOOD_REQUEST.search(value) and INFORMATION_REQUEST.search(value))
        and (
            direct_food_order
            or bool(DESIRE_REQUEST.search(value) and has_food)
            or bool(query and portions and value.startswith(query.casefold()))
        )
    )

    requested_checkout = bool(
        commands.intersection({"checkout", "check out", "preview", "review"})
        or CHECKOUT_REQUEST.search(value)
    )

    order_intent = explicit_order or implicit_order or (requested_checkout and has_food)

    prepare = order_intent or explicit_add

    if forbidden.intersection({"order", "ordering", "add", "adding"}):
        prepare = False

    if prepare and CONDITIONAL.search(value):
        return reject("Could you clarify the condition before I prepare your order?")

    preview = (
        prepare
        and (order_intent or requested_checkout)
        and not forbidden.intersection(
            {
                "checkout",
                "check out",
                "checking out",
                "preview",
                "review",
            }
        )
    )

    sufficiently_specified = bool(
        has_food
        or DIET_PATTERN.search(value)
        or constraints.get("spice_min") is not None
        or constraints.get("spice_max") is not None
        or any(field.startswith("min_") for field in price_bounds)
        or DELEGATION.search(value)
        or re.match(r"^(?:please\s+)?(?:choose|pick|select)\b", value)
    )

    automatic = prepare and sufficiently_specified

    if re.search(
        r"\b(?:let me choose|i will choose|show me options)\b",
        value,
    ):
        automatic = False

    guided = not sufficiently_specified or (prepare and not automatic)

    if guided:
        constraints["ranking"] = "nearest"

    action = {
        "kind": ("discovery.guided" if guided else "discovery.search"),
        "query": query,
        "cuisine": cuisine,
        "meal_type": meal_type,
        "quantity": quantity,
        "selection_hint": ("choose_best" if automatic else "ask_user"),
    }

    if restaurant:
        action["restaurant"] = {
            "source": "name",
            "value": restaurant,
        }

    steps = [
        {
            "id": "discover",
            "action": action,
        }
    ]

    if prepare:
        steps.append(
            {
                "id": "add",
                "depends_on": ["discover"],
                "action": {
                    "kind": "cart.add",
                    "quantity": quantity,
                    "target": {
                        "source": "step_result",
                        "from_step": "discover",
                    },
                },
            }
        )

        if preview:
            steps.append(
                {
                    "id": "preview",
                    "depends_on": ["add"],
                    "action": {"kind": "checkout.preview"},
                }
            )

    return authorize(
        {
            "constraints": constraints,
            "steps": steps,
        },
        order_intent=order_intent,
        automatic=automatic,
    )



def generic_price_discovery(message, profile, current_constraints, supported_allergens):
    """Fast path for an unambiguous, read-only price-constrained browse request.

    Deliberately excludes mutations, named foods and additional qualifiers;
    complex requests still use the semantic compiler and trusted filters.
    """
    value = normalize_message(message)
    try:
        bounds, residual = price_comparisons(value)
    except ValueError:
        return None

    # Existing upper-budget-only requests keep their original discovery policy.
    if not any(field.startswith("min_") for field in bounds):
        return None

    serving = SERVINGS_PATTERN.search(residual)
    quantity = numeric_value(serving.group(1)) if serving else 1
    if serving:
        residual = residual[:serving.start()] + residual[serving.end():]

    residual = " ".join(residual.split()).strip(" ,")
    if not re.fullmatch(
        r"(?:please )?(?:find|show|recommend|suggest|search for)(?: me)? "
        r"(?:(?:a|an|some|any|something|anything|food|dish|dishes|meal|meals|options) ?)+"
        r"(?:for|costing|priced at|at)?",
        residual,
    ):
        return None

    if not 1 <= quantity <= 100:
        return reject("Please specify a quantity between 1 and 100.")

    return authorize_semantic_plan(
        message,
        IntentPlan.model_validate({
            "constraints": {"ranking": "rating"},
            "steps": [{
                "id": "discover",
                "action": {"kind": "discovery.search", "quantity": quantity},
            }],
        }),
        profile,
        current_constraints,
        supported_allergens,
    )
