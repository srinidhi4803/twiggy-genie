import re
from dataclasses import dataclass
from decimal import Decimal

from backend.auth.schemas import ALLERGEN_ALIASES, ProfileConstraints
from backend.cart.schemas import CartConstraints
from backend.genie.clarifications import sanitize_semantic_clarifications
from backend.genie.executor import merge_constraints
from backend.genie.intent_resolver import NUMBER_WORDS, normalize_message
from backend.genie.intents import CartAddAction, IntentConstraints, IntentPlan
from backend.genie.price_constraints import PRICE_FIELDS, price_comparisons
from backend.input_normalization import DIET_ALIASES, normalize_diet

READ_ONLY_ACTIONS = {
    "discovery.search",
    "discovery.recommend",
    "discovery.guided",
    "cart.view",
    "conversation.clarify",
    "conversation.help",
    "conversation.out_of_scope",
    "preferences.view",
}

ORDER_PREPARATION_ACTIONS = {
    "cart.add",
    "checkout.preview",
}

COMMAND_PREFIX = (
    r"(?:^|[,;.!?]\s*|\b(?:and|then|please|can you|could you|"
    r"would you|i want to|i'd like to|i need to)\s+)"
)

COMMANDS = re.compile(
    COMMAND_PREFIX + r"(?:please\s+)?(order|add|checkout|check out|preview|review)\b"
)

NEGATED_COMMAND = re.compile(
    r"\b(?:don't|do not|never|must not|should not|not|without|no)\s+"
    r"(?:(?:actually|yet|automatically)\s+)?"
    r"(order|ordering|add|adding|checkout|check out|checking out|preview|review)\b"
)

CONDITIONAL = re.compile(r"\b(?:if|unless|provided that|only when|depending on)\b")

DELEGATION = re.compile(
    r"\b(?:choose|pick|select)\s+(?:the\s+best\s+)?for me\b"
    r"|\b(?:whatever|anything|something)\s+"
    r"(?:you|they|the chef|the restaurant)\s+"
    r"(?:recommend|suggest|choose|pick)\b"
)

DIET_PATTERN = re.compile(
    r"\b(?:"
    + "|".join(
        r"[\s_-]+".join(re.escape(part) for part in alias.split("_"))
        for alias in sorted(DIET_ALIASES, key=len, reverse=True)
    )
    + r")\b"
)

LIMIT_PATTERN = re.compile(
    r"(?<!no )(?<!not )\b(?:under|below|less than|at most|up to|within|"
    r"no more than|budget(?: is| of)?|maximum(?: of)?|"
    r"arrives? in|delivery in)\s*"
    r"(?::|=)?\s*(?:inr|rs\.?|\u20b9)?\s*"
    r"(\d+(?:,\d+)*(?:\.\d+)?)"
    r"(?!\d|[.,]\d)\s*"
    r"(minutes?|mins?|hours?|hrs?|rupees?|inr)?"
    r"(?:\s*(each|per dish|per item))?\b"
)

EXCLUSION_MARKER = re.compile(
    r"\b(?:without|no|avoid|exclude|allergic to|"
    r"allergy to|free of|free from)\s+"
)

NON_FOOD_EXCLUSIONS = re.compile(
    r"^(?:checkout|ordering|order|adding|add|preview|"
    r"(?:more|less) than|rush|need to|preference)\b"
)

QUANTITY_TOKEN = r"(?:[0-9]{1,3}|" + "|".join(sorted(NUMBER_WORDS, key=len, reverse=True)) + r")"

QUANTITY_PATTERN = re.compile(
    r"\b(?:order|add|get me|bring me|give me)\s+(?:me\s+|us\s+)?" + "(" + QUANTITY_TOKEN + r")\b"
)

SERVINGS_PATTERN = re.compile(
    r"\bfor\s+(" + QUANTITY_TOKEN + r")\b"
    r"(?!\s*(?:minutes?|mins?|hours?|hrs?|rupees?|inr))"
)


@dataclass(frozen=True)
class Authorization:
    plan: IntentPlan | None
    question: str | None = None
    delegated_selection: bool = False

    @property
    def ok(self):
        return self.plan is not None


def reject(question):
    return Authorization(plan=None, question=question)


def numeric_value(token):
    return int(token) if token.isdecimal() else NUMBER_WORDS[token]


def strictest(current, requested):
    if current is None:
        return requested
    if requested is None:
        return current
    return min(current, requested)


def allergen_vocabulary(codes):
    terms = {}

    for code in codes:
        spelling = code.replace("_", " ").casefold()
        terms[spelling] = code
        terms[code] = code
        terms[spelling.replace(" ", "-")] = code

        if not spelling.endswith("s"):
            terms[spelling + "s"] = code

    for alias, canonical in ALLERGEN_ALIASES.items():
        terms[alias] = canonical
        terms[alias.replace("_", " ")] = canonical
        terms[alias.replace("_", "-")] = canonical

    return terms


def extract_exclusions(message, codes, *, profile_allergens=()):
    terms = {term: {code} for term, code in allergen_vocabulary(codes).items()}

    if profile_allergens:
        for phrase in (
            "my allergen",
            "my allergy",
            "my allergens",
            "my allergies",
            "my saved allergen",
            "my saved allergy",
            "my known allergen",
            "my known allergy",
            "my known allergens",
            "my known allergies",
            "my recorded allergen",
            "my recorded allergy",
            "my recorded allergens",
            "my recorded allergies",
            "my saved allergens",
            "my saved allergies",
            "all my allergens",
            "all my allergies",
            "allergens in my profile",
            "allergies in my profile",
        ):
            terms[phrase] = set(profile_allergens)

    if not terms:
        return set(), False

    vocabulary = "|".join(re.escape(term) for term in sorted(terms, key=len, reverse=True))

    term_pattern = re.compile(r"(?:" + vocabulary + r")\b")

    excluded = set()
    unresolved = False

    for marker in EXCLUSION_MARKER.finditer(message):
        tail = message[marker.end() :]
        match = term_pattern.match(tail)

        if match is None:
            if not NON_FOOD_EXCLUSIONS.match(tail):
                unresolved = True
            continue

        excluded.update(terms[match.group()])

        offset = match.end()

        # Continue a list of known exclusions.
        while True:
            separator = re.match(
                r"\s*(?:,\s*(?:(?:and|or)\s+)?|/|\band\b|\bor\b)\s*",
                tail[offset:],
            )

            if separator is None:
                break

            next_offset = offset + separator.end()
            next_term = term_pattern.match(tail[next_offset:])

            if next_term is None:
                remainder = tail[next_offset:]

                # Do not confuse a new request clause with
                # another allergen in a list.
                if not re.match(
                    r"(?:i\b|my\b|under\b|within\b|"
                    r"please\b|then\b|add\b|order\b|prepare\b|"
                    r"vegetarian\b|veg\b|jain\b|"
                    r"arriv\w*\b|budget\b|show\b|"
                    r"with\b|deliver\w*\b|choose\b|pick\b|select\b|preview\b|checkout\b|recommend\b|find\b|search\b)",
                    remainder,
                ):
                    unresolved = True

                break

            excluded.update(terms[next_term.group()])
            offset = next_offset + next_term.end()

    for match in re.finditer(
        r"\b(" + vocabulary + r")(?:[- ]free|\s+allergy)\b",
        message,
    ):
        excluded.update(terms[match.group(1)])

    if re.search(r"\ballerg(?:ic|y|ies)\b", message) and not excluded:
        unresolved = True

    return excluded, unresolved


def extract_limits(message):
    budget = None
    max_price = None
    eta = None

    for match in LIMIT_PATTERN.finditer(message):
        value = Decimal(match.group(1).replace(",", ""))

        unit = match.group(2) or ""
        per_item = match.group(3) is not None

        if unit.startswith(("min", "hour", "hr")):
            if unit.startswith(("hour", "hr")):
                value *= 60

            parsed = min(int(value), 240)

            eta = strictest(eta, parsed)

        elif per_item:
            max_price = strictest(max_price, int(value))

        else:
            budget = strictest(budget, int(value))

    return budget, max_price, eta


RATING_NUMBER = r"(?:[0-9]+(?:\.[0-9]+)?|zero|one|two|three|four|five)"

RATING_VALUE = re.compile(
    r"\b(?:rating(?:\s+of)?|rated)\s*(?::|=)?\s*"
    r"(?:(?:at least|above|over|more than|minimum(?: of)?|"
    r"under|below|less than|at most|no more than|exactly)\s+)?"
    r"(?P<leading>" + RATING_NUMBER + r")\b"
    r"|\b(?P<trailing>" + RATING_NUMBER + r")"
    r"\s*\+?\s*-?\s*(?:stars?|starred)\b"
)

UNSUPPORTED_RATING_BOUND = re.compile(
    r"\b(?:under|below|less than|at most|no more than|exactly)\s+"
    r"(?:(?:a\s+)?(?:restaurant\s+)?"
    r"(?:rating(?:\s+of)?|rated)\s+)?$"
)


def extract_rating_floor(message):
    matches = list(RATING_VALUE.finditer(message))

    if not matches:
        return None, message, False

    if re.search(
        r"\b(?:dish|item|food)\s+(?:rating|rated)\b",
        message,
    ):
        # The existing intent rating field refers to the restaurant.
        return None, message, True

    ratings = []
    scrubbed = list(message)

    for match in matches:
        field = "leading" if match.group("leading") else "trailing"

        token = match.group(field)
        number_start = match.start(field)

        before = message[max(0, number_start - 80) : number_start]

        if UNSUPPORTED_RATING_BOUND.search(before):
            return None, message, True

        rating = float(NUMBER_WORDS[token]) if token in NUMBER_WORDS else float(token)

        if not 0 <= rating <= 5:
            return None, message, True

        ratings.append(rating)

        # Keep rating numbers out of monetary-limit extraction.
        scrubbed[match.start() : match.end()] = " " * (match.end() - match.start())

    if len(set(ratings)) != 1:
        return None, message, True

    return ratings[0], "".join(scrubbed), False


def proposed_constraints(plan):
    requirements = [plan.constraints]

    for step in plan.steps:
        constraints = getattr(step.action, "constraints", None)

        if constraints is not None:
            requirements.append(constraints)

    return requirements


def verify_numeric_limits(plan, protected, max_price, *, comparison=False):
    # A total budget also bounds the price of an individual item.
    price_bound = strictest(max_price, protected.budget)

    bounds = {
        "budget": protected.budget,
        "max_price": price_bound,
        "max_eta_minutes": protected.max_eta_minutes,
    }

    questions = {
        "budget": "What total budget would you like me to use?",
        "max_price": "What maximum price per dish would you like?",
        "max_eta_minutes": "What maximum delivery time would you prefer?",
    }

    for requirement in proposed_constraints(plan):
        for field, authorized in bounds.items():
            if comparison and field in {"budget", "max_price"}:
                # A model may represent a price target as a budget. Ignore that
                # representation; trusted price bounds and actual caps are rebuilt.
                continue
            proposed = getattr(requirement, field)

            if proposed is not None and (authorized is None or proposed < authorized):
                # A stricter model-only limit is not user authorization.
                return questions[field]

    return None


def strip_model_numeric_limits(plan):
    payload = plan.model_dump()

    blocks = [payload["constraints"]]

    for step in payload["steps"]:
        constraints = step["action"].get("constraints")

        if constraints is not None:
            blocks.append(constraints)

    for block in blocks:
        for field in (
            "budget",
            "max_price",
            "max_eta_minutes",
            "min_rating",
            *PRICE_FIELDS,
        ):
            block[field] = None
        # History access in the native workflow requires its explicit deterministic route.
        if block.get("ranking") == "personalized":
            block["ranking"] = "relevance"

    return IntentPlan.model_validate(payload)


def authorize_semantic_plan(
    message,
    plan,
    profile: ProfileConstraints,
    current_constraints,
    supported_allergens,
    *,
    trusted_order_intent=False,
):
    value = normalize_message(message)

    kinds = {step.action.kind for step in plan.steps}

    unsupported = kinds - READ_ONLY_ACTIONS - ORDER_PREPARATION_ACTIONS

    if unsupported:
        return reject(
            "Please specify the cart change explicitly, or use the relevant cart controls."
        )

    proposed_mutations = kinds & ORDER_PREPARATION_ACTIONS

    if proposed_mutations and CONDITIONAL.search(value):
        return reject(
            "Could you clarify the condition that must be met before preparing your order?"
        )

    commands = {"checkout" if item == "check out" else item for item in COMMANDS.findall(value)}

    # An order-related information request is not an order command.
    if re.match(
        r"^(?:please\s+)?order\s+(?:status|history|number|id|tracking|total)\b",
        value,
    ):
        commands.discard("order")

    if trusted_order_intent:
        commands.add("order")

    forbidden = {
        "checkout" if item in {"check out", "checking out"} else item
        for item in NEGATED_COMMAND.findall(value)
    }

    if "cart.add" in kinds:
        if not commands.intersection({"add", "order"}):
            return reject(
                "Would you like a recommendation, or would you like me to add an item to your cart?"
            )

        if forbidden.intersection({"add", "adding", "order", "ordering"}):
            return reject("Please clarify whether you want items added to your cart.")

    if "checkout.preview" in kinds:
        if not commands.intersection({"order", "checkout", "preview", "review"}):
            return reject("Please request a checkout preview when you are ready.")

        if forbidden.intersection({"order", "ordering", "checkout", "preview", "review"}):
            return reject("Please clarify whether you want a checkout preview.")

    additions = [step.action for step in plan.steps if isinstance(step.action, CartAddAction)]

    if any(action.target.source != "step_result" for action in additions):
        return reject("Which eligible dish should I add? I need a verified catalogue result.")

    try:
        price_bounds, quantity_text = price_comparisons(value)
    except ValueError:
        return reject("Please specify a valid monetary price or range.")

    quantities = [numeric_value(match.group(1)) for match in QUANTITY_PATTERN.finditer(quantity_text)]

    if not quantities:
        servings = SERVINGS_PATTERN.search(quantity_text)

        if servings is not None:
            quantities = [numeric_value(servings.group(1))]

    if additions:
        if len(additions) == 1:
            expected = quantities[0] if quantities else 1

            if len(set(quantities)) > 1 or additions[0].quantity != expected:
                return reject("How many portions would you like?")

        elif quantities:
            return reject("Please specify the quantity of each dish separately.")

        elif any(action.quantity != 1 for action in additions):
            return reject("How many portions of each dish would you like?")

    exclusions, unresolved = extract_exclusions(
        value,
        set(supported_allergens) | set(profile.allergens),
        profile_allergens=profile.allergens,
    )

    if unresolved:
        return reject("Which exact ingredient or allergen should I exclude?")

    rating, limits_message, unresolved_rating = extract_rating_floor(value)

    if unresolved_rating:
        return reject(
            "What minimum restaurant rating would you prefer, on a scale of zero to five?"
        )

    budget, max_price, eta = extract_limits(limits_message)

    if any(item is not None and item < 1 for item in (budget, max_price, eta)):
        return reject("Please provide a valid budget or delivery time.")

    diets = []

    for match in DIET_PATTERN.finditer(value):
        term = normalize_diet(match.group())

        prefix = value[max(0, match.start() - 12) : match.start()]

        if re.search(r"\b(?:not|no)\s*$", prefix):
            return reject("Which dietary preference should I apply?")

        diets.append(term)

    protected = CartConstraints(
        diet=profile.diet,
        allergens=profile.allergens,
        budget=profile.budget,
    )

    protected = merge_constraints(
        protected,
        current_constraints,
    )

    for diet in diets:
        protected = merge_constraints(
            protected,
            CartConstraints(diet=diet),
        )

    protected = merge_constraints(
        protected,
        CartConstraints(
            allergens=sorted(exclusions),
            budget=budget,
            max_eta_minutes=eta,
        ),
    )

    numeric_question = verify_numeric_limits(
        plan,
        protected,
        max_price,
        comparison=any(field.startswith("min_") for field in price_bounds),
    )

    if numeric_question is not None:
        return reject(numeric_question)

    # Discard model-generated clarification wording before persistence.
    plan = sanitize_semantic_clarifications(plan, protected)

    # Reconstruct numeric limits from trusted request evidence.
    # Preserve model-derived dietary and allergen restrictions.
    plan = strip_model_numeric_limits(plan)

    protected = merge_constraints(
        protected,
        plan.constraints,
    )

    constraints = IntentConstraints.model_validate(
        {
            **plan.constraints.model_dump(),
            **protected.model_dump(),
            "max_price": max_price,
            "min_rating": rating,
            **price_bounds,
        }
    )

    validated = IntentPlan.model_validate(
        {
            **plan.model_dump(),
            "constraints": constraints.model_dump(),
        }
    )

    return Authorization(
        plan=validated,
        delegated_selection=bool(
            commands.intersection({"order", "add"}) and DELEGATION.search(value)
        ),
    )
