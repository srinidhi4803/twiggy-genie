import re
from dataclasses import dataclass
from decimal import Decimal

from backend.auth.schemas import ALLERGEN_ALIASES, ProfileConstraints
from backend.cart.schemas import CartConstraints
from backend.genie.executor import merge_constraints
from backend.genie.intent_resolver import NUMBER_WORDS, normalize_message
from backend.genie.intents import CartAddAction, IntentConstraints, IntentPlan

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
    r"|\b(?:whatever you recommend|anything you recommend)\b"
)

DIET_PATTERN = re.compile(
    r"\b(non[\s-]?veg(?:etarian)?|eggetarian|"
    r"jain|veg(?:etarian)?)\b"
)

LIMIT_PATTERN = re.compile(
    r"\b(?:under|below|less than|at most|up to|within|"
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
    r"more than|rush|need to|preference)\b"
)

QUANTITY_TOKEN = r"(?:[0-9]{1,3}|" + "|".join(sorted(NUMBER_WORDS, key=len, reverse=True)) + r")"

QUANTITY_PATTERN = re.compile(r"\b(?:order|add)\s+(?:me\s+|us\s+)?" + "(" + QUANTITY_TOKEN + r")\b")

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
        terms[spelling.replace(" ", "-")] = code

        if not spelling.endswith("s"):
            terms[spelling + "s"] = code

    for alias, canonical in ALLERGEN_ALIASES.items():
        terms[alias.replace("_", " ")] = canonical
        terms[alias.replace("_", "-")] = canonical

    return terms


def extract_exclusions(message, codes):
    terms = allergen_vocabulary(codes)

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

        excluded.add(terms[match.group()])

        offset = match.end()

        # Continue a list of known exclusions.
        while True:
            separator = re.match(
                r"\s*(?:,|/|\band\b|\bor\b)\s*",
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
                    r"please\b|then\b|add\b|order\b|"
                    r"vegetarian\b|veg\b|jain\b|"
                    r"arriv\w*\b|budget\b|show\b|"
                    r"with\b|deliver\w*\b|choose\b|pick\b|select\b|preview\b|checkout\b|recommend\b|find\b|search\b)",
                    remainder,
                ):
                    unresolved = True

                break

            excluded.add(terms[next_term.group()])
            offset = next_offset + next_term.end()

    for match in re.finditer(
        r"\b(" + vocabulary + r")(?:[- ]free|\s+allergy)\b",
        message,
    ):
        excluded.add(terms[match.group(1)])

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


def authorize_semantic_plan(
    message,
    plan,
    profile: ProfileConstraints,
    current_constraints,
    supported_allergens,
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

    quantities = [numeric_value(match.group(1)) for match in QUANTITY_PATTERN.finditer(value)]

    if not quantities:
        servings = SERVINGS_PATTERN.search(value)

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
    )

    if unresolved:
        return reject("Which exact ingredient or allergen should I exclude?")

    budget, max_price, eta = extract_limits(value)

    if any(item is not None and item < 1 for item in (budget, max_price, eta)):
        return reject("Please provide a valid budget or delivery time.")

    diets = []

    for match in DIET_PATTERN.finditer(value):
        term = match.group().replace("-", "").replace(" ", "")

        prefix = value[max(0, match.start() - 12) : match.start()]

        if re.search(r"\b(?:not|no)\s*$", prefix):
            return reject("Which dietary preference should I apply?")

        if term.startswith("nonveg"):
            diets.append("nonveg")
        elif term.startswith("veg"):
            diets.append("veg")
        else:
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

    protected = merge_constraints(
        protected,
        plan.constraints,
    )

    constraints = IntentConstraints.model_validate(
        {
            **plan.constraints.model_dump(),
            **protected.model_dump(),
            "max_price": strictest(plan.constraints.max_price, max_price),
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
