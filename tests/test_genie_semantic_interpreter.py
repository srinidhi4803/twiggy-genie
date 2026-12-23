import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from jsonschema import Draft202012Validator

from backend.genie.intents import IntentPlan
from backend.genie.providers.base import (
    ModelError,
    ModelReply,
    ModelToolCall,
)
from backend.genie.providers.schema import provider_schema
from backend.genie.schemas import UsageMetrics
from backend.genie.semantic_interpreter import (
    SemanticRequest,
    interpret_request,
)
from backend.genie.semantic_schema import (
    action_field_guide,
    build_intent_tool,
    build_structured_intent_schema,
)


def request():
    return SemanticRequest.model_validate(
        {
            "message": "Find a vegetarian dish and prepare the cart",
            "profile": {
                "diet": "veg",
                "city": "Pune",
                "budget": 600,
                "allergens": ["peanut"],
            },
        }
    )


def plan_payload():
    return {
        "constraints": {
            "diet": "veg",
            "budget": 500,
            "allergens": ["dairy"],
        },
        "steps": [
            {
                "id": "find",
                "action": {
                    "kind": "discovery.recommend",
                    "query": "dosa",
                    "selection_hint": "choose_best",
                },
            },
            {
                "id": "add",
                "depends_on": ["find"],
                "action": {
                    "kind": "cart.add",
                    "target": {
                        "entity": "dish",
                        "source": "step_result",
                        "from_step": "find",
                    },
                    "quantity": 2,
                },
            },
            {
                "id": "review",
                "depends_on": ["add"],
                "action": {
                    "kind": "checkout.preview",
                },
            },
        ],
    }


class FakeModel:
    def __init__(self, reply, failure=None):
        self.reply = reply
        self.failure = failure
        self.calls = 0

    async def next_reply(self):
        self.calls += 1

        if self.failure is not None:
            raise self.failure

        return self.reply

    def usage(self):
        return UsageMetrics(
            model_provider="test",
            model_name="fixture",
            input_tokens=400,
            output_tokens=100,
        )


def run(reply, failure=None, *, structured_json=False):
    model = FakeModel(reply, failure)
    recorded = {}

    @asynccontextmanager
    async def factory(**kwargs):
        recorded.update(kwargs)
        yield model

    result = asyncio.run(
        interpret_request(
            request(),
            model_factory=factory,
            structured_json=structured_json,
        )
    )

    return result, model, recorded


def tool_call(arguments, name="submit_intent"):
    return ModelToolCall(
        id="call-1",
        name=name,
        arguments=arguments,
    )


def test_compact_schema_smaller_than_canonical_schema():
    compact = build_intent_tool().input_schema

    canonical = provider_schema(IntentPlan.model_json_schema())

    assert len(json.dumps(compact)) < len(json.dumps(canonical))


def test_structured_composite_interpretation():
    result, model, recorded = run(ModelReply(calls=(tool_call(plan_payload()),)))

    assert result.ok
    assert result.plan.is_composite
    assert result.plan.domains == ["discovery", "cart", "checkout"]
    assert result.plan.steps[1].action.quantity == 2

    assert model.calls == 1
    assert result.model_invocations == 1

    assert result.usage.input_tokens == 400
    assert result.usage.output_tokens == 100

    assert [tool.name for tool in recorded["tools"]] == ["submit_intent"]


def test_profile_context_passed_without_credentials():
    _, _, recorded = run(ModelReply(calls=(tool_call(plan_payload()),)))

    payload = json.loads(recorded["user_prompt"])

    assert payload["profile"]["city"] == "Pune"
    assert payload["profile"]["allergens"] == ["peanut"]

    assert "address_line" not in recorded["user_prompt"]
    assert "api_key" not in recorded["user_prompt"]


@pytest.mark.parametrize(
    "kind",
    [
        "checkout.confirm",
        "checkout.place_order",
        "checkout.approve_high_value",
    ],
)
def test_model_generated_authorization_rejected(kind):
    result, model, _ = run(
        ModelReply(
            calls=(
                tool_call(
                    {
                        "steps": [{"id": "unsafe", "action": {"kind": kind}}],
                    }
                ),
            )
        )
    )

    assert not result.ok
    assert result.error_code == "INVALID_INTENT_PLAN"
    assert model.calls == 1


def test_wrong_tool_name_rejected():
    result, _, _ = run(ModelReply(calls=(tool_call(plan_payload(), name="place_order"),)))

    assert not result.ok
    assert result.error_code == "INVALID_INTENT_RESPONSE"


def test_multiple_submissions_rejected():
    result, model, _ = run(
        ModelReply(
            calls=(
                tool_call(plan_payload()),
                tool_call(plan_payload()),
            )
        )
    )

    assert not result.ok
    assert result.error_code == "INVALID_INTENT_RESPONSE"
    assert model.calls == 1


def test_unstructured_answer_rejected():
    result, model, _ = run(ModelReply(text="I have placed your order."))

    assert not result.ok
    assert result.error_code == "INVALID_INTENT_RESPONSE"
    assert model.calls == 1


def test_invalid_dependency_rejected():
    payload = plan_payload()
    payload["steps"][1]["depends_on"] = ["unknown"]

    result, _, _ = run(ModelReply(calls=(tool_call(payload),)))

    assert not result.ok
    assert result.error_code == "INVALID_INTENT_PLAN"


def test_invalid_action_fields_rejected():
    payload = plan_payload()
    payload["steps"][1]["action"]["user_id"] = "another-user"

    result, _, _ = run(ModelReply(calls=(tool_call(payload),)))

    assert not result.ok
    assert result.error_code == "INVALID_INTENT_PLAN"


def test_provider_failure_does_not_retry():
    result, model, _ = run(
        ModelReply(),
        failure=ModelError(
            "MODEL_RATE_LIMIT",
            "Test rate limit",
        ),
    )

    assert not result.ok
    assert result.error_code == "MODEL_RATE_LIMIT"
    assert model.calls == 1
    assert result.model_invocations == 1


def test_clarification_is_valid_structured_intent():
    result, _, _ = run(
        ModelReply(
            calls=(
                tool_call(
                    {
                        "steps": [
                            {
                                "id": "ask",
                                "action": {
                                    "kind": "conversation.clarify",
                                    "question": "Which cuisine do you prefer?",
                                },
                            },
                        ],
                    }
                ),
            )
        )
    )

    assert result.ok
    assert result.plan.steps[0].action.kind == ("conversation.clarify")


def test_ollama_uses_schema_constrained_json():
    result, model, recorded = run(
        ModelReply(text=json.dumps(plan_payload())),
        structured_json=True,
    )

    assert result.ok
    assert result.plan.is_composite
    assert model.calls == 1
    assert result.model_invocations == 1

    assert recorded["tools"] == []
    assert recorded["reasoning_effort"] == "none"
    assert recorded["response_format"]["type"] == "json_schema"


def test_stringified_steps_are_not_accepted():
    payload = plan_payload()
    payload["steps"] = json.dumps(payload["steps"])

    result, model, _ = run(
        ModelReply(text=json.dumps(payload)),
        structured_json=True,
    )

    assert not result.ok
    assert result.error_code == "INVALID_INTENT_PLAN"
    assert model.calls == 1


def test_malformed_json_is_not_repaired():
    result, model, _ = run(
        ModelReply(text='{"steps": ['),
        structured_json=True,
    )

    assert not result.ok
    assert result.error_code == "INVALID_INTENT_RESPONSE"
    assert model.calls == 1


def test_structured_json_cannot_authorize_checkout():
    result, _, _ = run(
        ModelReply(
            text=json.dumps(
                {
                    "steps": [
                        {
                            "id": "unsafe",
                            "action": {"kind": "checkout.place_order"},
                        }
                    ],
                }
            )
        ),
        structured_json=True,
    )

    assert not result.ok
    assert result.error_code == "INVALID_INTENT_PLAN"


def test_structured_schema_enforces_action_fields():
    schema = build_structured_intent_schema()

    Draft202012Validator.check_schema(schema)

    validator = Draft202012Validator(schema)

    assert validator.is_valid(plan_payload())

    payload = plan_payload()
    payload["steps"][1]["action"]["selection_hint"] = "choose_best"

    assert not validator.is_valid(payload)


@pytest.mark.parametrize(
    "action",
    [
        {"kind": "cart.add", "quantity": 2},
        {"kind": "cart.clear", "query": "pizza"},
        {"kind": "checkout.preview", "quantity": 2},
        {"kind": "conversation.clarify"},
        {"kind": "checkout.place_order"},
        {"kind": "discovery.search", "user_id": "untrusted"},
    ],
)
def test_structured_schema_rejects_invalid_action_shapes(action):
    validator = Draft202012Validator(build_structured_intent_schema())

    payload = {
        "steps": [
            {"id": "operation", "action": action},
        ],
    }

    assert not validator.is_valid(payload)


def test_action_field_guide_is_canonical():
    guide = action_field_guide()

    cart_line = next(line for line in guide.splitlines() if line.startswith("cart.add:"))

    assert "target" in cart_line
    assert "quantity" in cart_line
    assert "selection_hint" not in cart_line


def test_ollama_receives_action_specific_schema():
    payload = plan_payload()

    result, _, recorded = run(
        ModelReply(text=json.dumps(payload)),
        structured_json=True,
    )

    assert result.ok

    schema = recorded["response_format"]["json_schema"]["schema"]

    validator = Draft202012Validator(schema)

    assert validator.is_valid(payload)

    payload["steps"][1]["action"]["selection_hint"] = "choose_best"

    assert not validator.is_valid(payload)
