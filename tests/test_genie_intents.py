import pytest
from pydantic import ValidationError

from backend.genie.intents import (
    EntityReference,
    IntentPlan,
)


def step(identifier, kind, depends_on=None, **fields):
    return {
        "id": identifier,
        "depends_on": depends_on or [],
        "action": {"kind": kind, **fields},
    }


def reference(source, **fields):
    return {"source": source, **fields}


def test_single_intent():
    plan = IntentPlan.model_validate(
        {
            "steps": [step("view", "cart.view")],
        }
    )

    assert plan.domains == ["cart"]
    assert not plan.is_composite


def test_composite_order_preparation():
    plan = IntentPlan.model_validate(
        {
            "constraints": {
                "diet": "veg",
                "allergens": ["peanuts"],
                "budget": 600,
                "max_eta_minutes": 30,
            },
            "steps": [
                step(
                    "find",
                    "discovery.recommend",
                    query="dosa",
                    quantity=2,
                ),
                step(
                    "remove_drink",
                    "cart.remove",
                    target=reference("name", value="juice"),
                ),
                step(
                    "add",
                    "cart.add",
                    depends_on=["find", "remove_drink"],
                    target=reference(
                        "step_result",
                        from_step="find",
                    ),
                    quantity=2,
                ),
                step(
                    "preview",
                    "checkout.preview",
                    depends_on=["add"],
                ),
            ],
        }
    )

    assert plan.is_composite
    assert plan.domains == ["discovery", "cart", "checkout"]
    assert plan.constraints.allergens == ["peanut"]
    assert plan.steps[2].action.quantity == 2


def test_round_trip_serialization():
    plan = IntentPlan.model_validate(
        {
            "steps": [
                step("find", "discovery.guided"),
            ],
        }
    )

    restored = IntentPlan.model_validate_json(plan.model_dump_json())

    assert restored == plan


def test_contextual_quantity_edit():
    plan = IntentPlan.model_validate(
        {
            "steps": [
                step(
                    "change",
                    "cart.set_quantity",
                    target=reference("context"),
                    quantity=2,
                ),
            ],
        }
    )

    assert plan.steps[0].action.target.source == "context"


def test_offered_option_selection():
    plan = IntentPlan.model_validate(
        {
            "steps": [
                step(
                    "choose",
                    "conversation.select",
                    target=reference(
                        "offered_option",
                        entity="dish",
                        ordinal=2,
                    ),
                ),
            ],
        }
    )

    assert plan.steps[0].action.target.ordinal == 2


@pytest.mark.parametrize(
    "kind",
    [
        "checkout.confirm",
        "checkout.place_order",
        "checkout.approve_high_value",
        "place_order",
    ],
)
def test_order_authorization_not_in_intent_vocabulary(kind):
    with pytest.raises(ValidationError):
        IntentPlan.model_validate(
            {
                "steps": [step("unsafe", kind)],
            }
        )


@pytest.mark.parametrize("quantity", [0, -1, 101, "2", True])
def test_invalid_quantities_rejected(quantity):
    with pytest.raises(ValidationError):
        IntentPlan.model_validate(
            {
                "steps": [
                    step(
                        "add",
                        "cart.add",
                        target=reference("name", value="dosa"),
                        quantity=quantity,
                    ),
                ],
            }
        )


def test_unknown_action_rejected():
    with pytest.raises(ValidationError):
        IntentPlan.model_validate(
            {
                "steps": [step("unknown", "invented.action")],
            }
        )


def test_duplicate_step_ids_rejected():
    with pytest.raises(ValidationError):
        IntentPlan.model_validate(
            {
                "steps": [
                    step("same", "cart.view"),
                    step("same", "cart.view"),
                ],
            }
        )


def test_forward_dependency_rejected():
    with pytest.raises(ValidationError):
        IntentPlan.model_validate(
            {
                "steps": [
                    step(
                        "first",
                        "cart.view",
                        depends_on=["later"],
                    ),
                    step("later", "cart.view"),
                ],
            }
        )


def test_duplicate_dependencies_rejected():
    with pytest.raises(ValidationError):
        IntentPlan.model_validate(
            {
                "steps": [
                    step("read", "cart.view"),
                    step(
                        "preview",
                        "checkout.preview",
                        depends_on=["read", "read"],
                    ),
                ],
            }
        )


def test_result_reference_requires_dependency():
    with pytest.raises(ValidationError):
        IntentPlan.model_validate(
            {
                "steps": [
                    step("find", "discovery.search"),
                    step(
                        "add",
                        "cart.add",
                        target=reference(
                            "step_result",
                            from_step="find",
                        ),
                    ),
                ],
            }
        )


def test_incompatible_result_reference_rejected():
    with pytest.raises(ValidationError):
        IntentPlan.model_validate(
            {
                "steps": [
                    step("history", "orders.history"),
                    step(
                        "add",
                        "cart.add",
                        depends_on=["history"],
                        target=reference(
                            "step_result",
                            from_step="history",
                        ),
                    ),
                ],
            }
        )


def test_decision_boundary_cannot_be_bypassed():
    with pytest.raises(ValidationError):
        IntentPlan.model_validate(
            {
                "steps": [
                    step("review", "checkout.preview"),
                    step("clear", "cart.clear"),
                ],
            }
        )


def test_budget_change_is_only_a_proposal():
    plan = IntentPlan.model_validate(
        {
            "steps": [
                step(
                    "budget",
                    "preferences.request_budget_change",
                    proposed_budget=3000,
                ),
            ],
        }
    )

    assert plan.steps[0].action.scope == "request"

    payload = plan.model_dump()
    payload["steps"][0]["action"]["approved"] = True

    with pytest.raises(ValidationError):
        IntentPlan.model_validate(payload)


def test_invalid_reference_rejected():
    with pytest.raises(ValidationError):
        EntityReference.model_validate(
            {
                "entity": "dish",
                "source": "offered_option",
                "value": "unexpected name",
            }
        )


def test_wrong_entity_type_rejected():
    with pytest.raises(ValidationError):
        IntentPlan.model_validate(
            {
                "steps": [
                    step(
                        "add",
                        "cart.add",
                        target=reference(
                            "name",
                            entity="restaurant",
                            value="Example Restaurant",
                        ),
                    ),
                ],
            }
        )


def test_identity_injection_rejected():
    with pytest.raises(ValidationError):
        IntentPlan.model_validate(
            {
                "steps": [
                    step(
                        "view",
                        "cart.view",
                        user_id="another-user",
                    ),
                ],
            }
        )


def test_invalid_constraint_ranges_rejected():
    with pytest.raises(ValidationError):
        IntentPlan.model_validate(
            {
                "constraints": {
                    "spice_min": 5,
                    "spice_max": 1,
                },
                "steps": [step("find", "discovery.search")],
            }
        )


def test_zero_quantity_adjustment_rejected():
    with pytest.raises(ValidationError):
        IntentPlan.model_validate(
            {
                "steps": [
                    step(
                        "adjust",
                        "cart.adjust_quantity",
                        target=reference("context"),
                        delta=0,
                    ),
                ],
            }
        )


def test_empty_plan_rejected():
    with pytest.raises(ValidationError):
        IntentPlan.model_validate({"steps": []})
