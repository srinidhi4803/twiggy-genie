from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models import Allergen, Cart, CartAllergen, UserProfile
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
    respect_cart=False,
):
    supported = session.scalars(select(Allergen.code)).all()

    cart = session.scalar(select(Cart).where(Cart.user_id == profile.user_id))

    if respect_cart and cart is not None:
        # A discovery request for an existing cart must not relax saved cart
        # restrictions. Standalone browsing remains independent.
        diet_strength = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}
        diets = [diet for diet in (requested_diet, cart.requested_diet) if diet is not None]
        requested_diet = max(diets, key=diet_strength.get) if diets else None
        requested_allergens = set(requested_allergens) | set(
            session.scalars(
                select(CartAllergen.allergen_code).where(CartAllergen.cart_id == cart.id)
            ).all()
        )
        budgets = [
            limit
            for limit in (requested_budget_paise, cart.requested_budget_paise)
            if limit is not None
        ]
        requested_budget_paise = min(budgets) if budgets else None
        deadlines = [
            limit for limit in (max_eta_minutes, cart.max_eta_minutes) if limit is not None
        ]
        max_eta_minutes = min(deadlines) if deadlines else None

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
