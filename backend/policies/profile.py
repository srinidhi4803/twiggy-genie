from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models import Allergen, UserProfile
from backend.policies.constraints import PolicyViolation, build_policy


def get_user_profile(session: Session, user_id: UUID) -> UserProfile:
    profile = session.get(UserProfile, user_id)

    if profile is None:
        raise PolicyViolation("PROFILE_NOT_FOUND", "User profile not found")

    return profile


def policy_for_profile(
    session: Session,
    profile: UserProfile,
    *,
    requested_diet=None,
    requested_allergens=(),
    requested_budget_paise=None,
    max_eta_minutes=None,
):
    supported = session.scalars(select(Allergen.code)).all()

    return build_policy(
        city=profile.city,
        profile_diet=profile.diet,
        profile_allergens=[item.allergen_code for item in profile.allergens],
        profile_budget_paise=profile.default_budget_paise,
        supported_allergens=supported,
        requested_diet=requested_diet,
        requested_allergens=requested_allergens,
        requested_budget_paise=requested_budget_paise,
        max_eta_minutes=max_eta_minutes,
    )
