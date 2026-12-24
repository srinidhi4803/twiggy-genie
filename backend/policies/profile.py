from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models import Allergen, Cart, UserProfile
from backend.policies.constraints import PolicyViolation, build_policy


def get_user_profile(session: Session, user_id: UUID) -> UserProfile:
    profile = session.get(UserProfile, user_id)

    if profile is None:
        raise PolicyViolation("PROFILE_NOT_FOUND", "User profile not found")

    return profile


def authorized_cart_budget(profile, cart):
    if (
        cart is not None
        and cart.approved_budget_paise is not None
        and cart.approved_budget_profile_version == profile.version
    ):
        return cart.approved_budget_paise

    return profile.default_budget_paise


def policy_for_profile(
    session: Session,
    profile: UserProfile,
    *,
    requested_diet=None,
    requested_allergens=(),
    requested_budget_paise=None,
    max_eta_minutes=None,
    price_quote=False,
):
    supported = session.scalars(select(Allergen.code)).all()

    cart = session.scalar(select(Cart).where(Cart.user_id == profile.user_id))

    return build_policy(
        city=profile.city,
        profile_diet=profile.diet,
        profile_allergens=[item.allergen_code for item in profile.allergens],
        profile_budget_paise=(
            2_147_483_600 if price_quote else authorized_cart_budget(profile, cart)
        ),
        supported_allergens=supported,
        requested_diet=requested_diet,
        requested_allergens=requested_allergens,
        requested_budget_paise=(None if price_quote else requested_budget_paise),
        max_eta_minutes=max_eta_minutes,
    )
