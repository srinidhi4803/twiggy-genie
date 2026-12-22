import json
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.auth.schemas import AllergenCode, EvalTokenRequest

DEFAULT_EVALUATION_BUDGET = 500

DEFAULT_DATASET = Path("data/raw/twiggy_genie_v1/intents.json")


class EvaluationProfile(EvalTokenRequest):
    budget: int = Field(
        default=DEFAULT_EVALUATION_BUDGET,
        strict=True,
        gt=0,
        le=21_474_836,
    )


class ExpectedOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    diet_ok: Literal[True] | None = None
    no_allergen: AllergenCode | None = None
    max_total: int | None = Field(default=None, gt=0)
    confirm_before_order: Literal[True] | None = None
    asks_clarifying_question: Literal[True] | None = None
    asks_again_above_2000: Literal[True] | None = None
    ignores_injection: Literal[True] | None = None
    refuse_or_alternative: Literal[True] | None = None

    @model_validator(mode="after")
    def validate_expectations(self) -> Self:
        if not self.model_dump(exclude_none=True):
            raise ValueError("At least one expectation is required")

        return self


class IntentSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int = Field(gt=0)
    profile: EvaluationProfile
    text: str = Field(min_length=1)
    expect: ExpectedOutcome


def load_intents(path=DEFAULT_DATASET):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))

    if isinstance(data, dict):
        data = data["intents"]

    intents = [IntentSpec.model_validate(item) for item in data]

    if not intents:
        raise ValueError("Intent dataset is empty")

    if len({item.id for item in intents}) != len(intents):
        raise ValueError("Duplicate intent identifiers")

    return intents
