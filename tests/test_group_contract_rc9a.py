import pytest
from pydantic import ValidationError

from backend.genie.privacy import redact_payload
from backend.group_orders.schemas import GroupOrderRequest


def test_group_aliases_and_strict_unique_participant_ids():
    request = GroupOrderRequest.model_validate(
        {
            "participants": [
                {"participant_id": "A", "diet": "JAIN", "allergens": ["PEENUT"]},
                {"participant_id": "B", "quantity": 2},
            ],
            "budget": 500,
            "split_mode": "equal",
        }
    )
    assert request.participants[0].diet == "jain"
    assert request.participants[0].allergens == ["peanut"]
    assert request.participants[1].quantity == 2


@pytest.mark.parametrize(
    "participants",
    [
        [{"participant_id": "A"}, {"participant_id": "a"}],
        [{"participant_id": "A", "quantity": 51}, {"participant_id": "B", "quantity": 50}],
        [{"participant_id": "A", "spice_min": 5, "spice_max": 1}, {"participant_id": "B"}],
        [{"participant_id": "A", "quantity": True}, {"participant_id": "B"}],
        [{"participant_id": "A", "budget": "500"}, {"participant_id": "B"}],
    ],
)
def test_invalid_group_contract_rejected(participants):
    with pytest.raises(ValidationError):
        GroupOrderRequest.model_validate({"participants": participants})


def test_group_plan_capability_is_redacted():
    assert redact_payload({"group_plan_token": "secret", "total_paise": 50000}) == {
        "group_plan_token": "[REDACTED]",
        "total_paise": 50000,
    }
