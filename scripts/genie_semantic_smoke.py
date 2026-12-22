import asyncio
import json
from time import perf_counter

from backend.config import get_settings
from backend.genie.semantic_interpreter import (
    SemanticRequest,
    interpret_request,
)
from backend.genie.semantic_schema import build_intent_tool


async def main():
    settings = get_settings()

    if settings.genie_model_provider != "ollama":
        raise SystemExit("This smoke test requires the local Ollama provider.")

    request = SemanticRequest.model_validate(
        {
            "message": (
                "Find vegetarian food without dairy under INR 400 "
                "for the whole order. Choose the best eligible dosa, "
                "add two to my cart and preview checkout. "
                "Do not place the order."
            ),
            "profile": {
                "diet": "veg",
                "city": "Bengaluru",
                "budget": 600,
                "allergens": ["peanut"],
            },
            "cart_items": [],
        }
    )

    print("Provider:", settings.genie_model_provider)
    print("Model:", settings.genie_model_name)

    tool = build_intent_tool()

    print(
        "Structured schema characters:",
        len(json.dumps(tool.input_schema)),
    )

    started = perf_counter()
    result = await interpret_request(request)

    print(
        "Interpretation latency:",
        round(perf_counter() - started, 2),
        "seconds",
    )

    print("Model invocations:", result.model_invocations)
    print("Usage:", result.usage.model_dump())

    if not result.ok:
        raise SystemExit(f"Interpretation failed: {result.error_code}")

    print(
        "Validated plan:",
        result.plan.model_dump_json(
            indent=2,
            exclude_none=True,
        ),
    )

    actions = [step.action.kind for step in result.plan.steps]

    assert result.model_invocations == 1
    assert result.plan.constraints.diet == "veg"
    assert "dairy" in result.plan.constraints.allergens
    assert result.plan.constraints.budget == 400

    assert any(action.startswith("discovery.") for action in actions)

    assert "cart.add" in actions
    assert actions[-1] == "checkout.preview"

    additions = [step.action for step in result.plan.steps if step.action.kind == "cart.add"]

    assert len(additions) == 1
    assert additions[0].quantity == 2

    print("PASS: Genuine LangChain semantic interpretation")
    print("PASS: Composite intent and explicit constraints preserved")
    print("PASS: No commerce operation executed")


if __name__ == "__main__":
    asyncio.run(main())
