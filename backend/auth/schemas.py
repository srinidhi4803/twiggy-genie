from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
)

from backend.input_normalization import (
    ALLERGEN_ALIASES as ALLERGEN_ALIASES,  # noqa: PLC0414
    normalize_allergen,
    normalize_city,
    normalize_diet,
)

Diet = Annotated[
    Literal["veg", "jain", "eggetarian", "nonveg"],
    BeforeValidator(normalize_diet),
]

AllergenCode = Annotated[
    str,
    StringConstraints(
        min_length=1,
        max_length=32,
        pattern=r"^[a-z][a-z0-9_]*$",
    ),
    BeforeValidator(normalize_allergen),
]

CityName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    BeforeValidator(normalize_city),
]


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

            normalized.append(normalize_allergen(item))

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
