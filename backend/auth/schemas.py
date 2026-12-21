import re
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
)

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]

AllergenCode = Annotated[
    str,
    StringConstraints(
        min_length=1,
        max_length=32,
        pattern=r"^[a-z][a-z0-9_]*$",
    ),
]

CityName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
]

ALLERGEN_ALIASES = {
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "milk": "dairy",
    "eggs": "egg",
    "tree_nuts": "tree_nut",
    "soya": "soy",
    "shell_fish": "shellfish",
}


class ProfileConstraints(BaseModel):
    model_config = ConfigDict(extra="forbid")

    diet: Diet
    allergens: list[AllergenCode] = Field(default_factory=list, max_length=32)
    city: CityName
    budget: int = Field(strict=True, gt=0, le=21_474_836)

    @field_validator("allergens", mode="before")
    @classmethod
    def normalize_allergens(cls, value):
        if not isinstance(value, list):
            return value

        normalized = []

        for item in value:
            if not isinstance(item, str):
                raise ValueError("Allergens must be strings")  # noqa: TRY004

            code = re.sub(r"[\s-]+", "_", item.strip().lower())
            normalized.append(ALLERGEN_ALIASES.get(code, code))

        return sorted(set(normalized))


class ProfileInput(ProfileConstraints):
    address_line: str = Field(min_length=1, max_length=500)
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)


class EvalTokenRequest(ProfileConstraints):
    pass


class SignupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: SecretStr = Field(min_length=12, max_length=128)
    profile: ProfileInput


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: SecretStr = Field(max_length=128)
