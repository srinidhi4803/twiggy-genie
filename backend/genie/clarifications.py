from backend.genie.intents import IntentPlan

QUESTIONS = {
    "food_choice": "What kind of food would you like?",
    "cuisine": "Which cuisine would you prefer?",
    "quantity": "How many portions would you like?",
    "delivery_time": "What maximum delivery time would you prefer?",
    "restaurant": "Which restaurant would you prefer?",
    "ambiguous_reference": "Which item or order are you referring to?",
    "unrepresentable_condition": ("Could you clarify the condition I should apply?"),
    "unspecified": ("Could you clarify what you would like me to find or change?"),
}


def trusted_question(reason, constraints):
    if reason == "allergen_conflict":
        if constraints.allergens:
            return (
                "I cannot bypass your active allergen restrictions. "
                "Would you like me to find eligible alternatives?"
            )

        return "Which ingredient or allergen must I exclude?"

    if reason == "diet":
        return (
            "I will preserve your active dietary restrictions. What eligible food would you prefer?"
        )

    if reason == "budget":
        budget = constraints.budget

        if budget is not None:
            return (
                f"Your current budget limit is INR {budget}. "
                "Would you prefer a different quantity or a more "
                "affordable option?"
            )

        return "What total budget would you like me to use?"

    return QUESTIONS.get(reason, QUESTIONS["unspecified"])


def sanitize_semantic_clarifications(plan, constraints):
    payload = plan.model_dump()

    for step in payload["steps"]:
        action = step["action"]

        if action["kind"] == "conversation.clarify":
            # Model-generated prose is never trusted for rendering.
            action["question"] = trusted_question(
                action["reason"],
                constraints,
            )

    return IntentPlan.model_validate(payload)
