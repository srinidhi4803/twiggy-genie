from backend.genie.intents import (
    EntityReference,
    IntentConstraints,
    IntentStep,
)
from backend.genie.mcp_client import ToolSpec
from backend.genie.providers.schema import provider_schema


def intent_vocabulary() -> list[str]:
    schema = IntentStep.model_json_schema()

    mapping = schema["properties"]["action"]["discriminator"]["mapping"]

    return sorted(mapping)


def build_intent_tool() -> ToolSpec:
    # Compact wire schema for the model.
    # The canonical IntentPlan remains responsible for enforcing
    # action-specific required and forbidden fields.
    reference = provider_schema(EntityReference.model_json_schema())

    constraints = provider_schema(IntentConstraints.model_json_schema())

    string = {"type": "string"}
    integer = {"type": "integer"}

    action = {
        "type": "object",
        "additionalProperties": False,
        "required": ["kind"],
        "properties": {
            "kind": {
                "type": "string",
                "enum": intent_vocabulary(),
            },
            "query": string,
            "cuisine": string,
            "restaurant": reference,
            "target": reference,
            "replacement": reference,
            "targets": {
                "type": "array",
                "items": reference,
                "minItems": 2,
                "maxItems": 5,
            },
            "quantity": {
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
            },
            "delta": integer,
            "constraints": constraints,
            "selection_hint": {
                "type": "string",
                "enum": [
                    "ask_user",
                    "choose_best",
                    "user_specified",
                ],
            },
            "proposed_budget": integer,
            "scope": {
                "type": "string",
                "enum": ["request", "profile"],
            },
            "description": string,
            "question": string,
        },
    }

    return ToolSpec(
        name="submit_intent",
        description=(
            "Submit the complete ordered action plan. "
            "This describes intent only and executes nothing. "
            "Include only fields relevant to each action."
        ),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["steps"],
            "properties": {
                "constraints": constraints,
                "steps": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 12,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["id", "action"],
                        "properties": {
                            "id": {
                                "type": "string",
                                "pattern": r"^[a-z][a-z0-9_]{0,31}$",
                            },
                            "depends_on": {
                                "type": "array",
                                "items": {"type": "string"},
                                "maxItems": 12,
                            },
                            "action": action,
                        },
                    },
                },
            },
        },
    )
