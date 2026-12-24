from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import delete, insert, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, selectinload

from backend.cart.schemas import (
    AddToCartRequest,
    CartConstraints,
    CartIssue,
    CartLine,
    CartView,
    UpdateCartRequest,
)
from backend.catalogue.search import restaurant_view
from backend.models import Cart, CartAllergen, CartItem, Dish, Restaurant, UserProfile
from backend.policies.constraints import (
    PolicyViolation,
    enforce_budget,
    enforce_eta,
    enforce_food_policy,
    requires_additional_approval,
)
from backend.policies.eta import delivery_eta_minutes
from backend.policies.profile import authorized_cart_budget, policy_for_profile

MAX_CART_QUANTITY = 100

DIET_STRENGTH = {
    "nonveg": 0,
    "eggetarian": 1,
    "veg": 2,
    "jain": 3,
}


@dataclass(frozen=True)
class Restrictions:
    diet: str | None = None
    budget_paise: int | None = None
    max_eta_minutes: int | None = None
    allergens: frozenset[str] = frozenset()


def tighter_limit(current, requested):
    if current is None:
        return requested
    if requested is None:
        return current
    return min(current, requested)


def merge_restrictions(
    existing: Restrictions,
    requested: CartConstraints | None,
) -> Restrictions:
    if requested is None:
        return existing

    diets = [diet for diet in (existing.diet, requested.diet) if diet is not None]

    return Restrictions(
        diet=max(diets, key=DIET_STRENGTH.get) if diets else None,
        budget_paise=tighter_limit(
            existing.budget_paise,
            requested.budget * 100 if requested.budget is not None else None,
        ),
        max_eta_minutes=tighter_limit(
            existing.max_eta_minutes,
            requested.max_eta_minutes,
        ),
        allergens=existing.allergens | frozenset(requested.allergens),
    )


def lock_profile(session: Session, user_id: UUID, read_only=False):
    profile = session.scalar(
        select(UserProfile).where(UserProfile.user_id == user_id).with_for_update(read=read_only)
    )

    if profile is None:
        raise PolicyViolation("PROFILE_NOT_FOUND", "User profile not found")

    return profile


def lock_cart(
    session: Session,
    user_id: UUID,
    *,
    create=False,
    read_only=False,
):
    created = False

    if create:
        statement = (
            pg_insert(Cart.__table__)
            .values(id=uuid4(), user_id=user_id, version=1)
            .on_conflict_do_nothing(index_elements=["user_id"])
            .returning(Cart.id)
        )

        created = session.scalar(statement) is not None

    cart = session.scalar(
        select(Cart).where(Cart.user_id == user_id).with_for_update(read=read_only)
    )

    return cart, created


def read_cart_state(session: Session, cart: Cart):
    return dict(
        session.execute(
            select(CartItem.dish_id, CartItem.quantity).where(CartItem.cart_id == cart.id)
        ).all()
    )


def read_restrictions(session: Session, cart: Cart) -> Restrictions:
    allergens = session.scalars(
        select(CartAllergen.allergen_code).where(CartAllergen.cart_id == cart.id)
    ).all()

    return Restrictions(
        diet=cart.requested_diet,
        budget_paise=cart.requested_budget_paise,
        max_eta_minutes=cart.max_eta_minutes,
        allergens=frozenset(allergens),
    )


def check_version(cart: Cart, created: bool, expected_version: int | None):
    actual = 0 if created else cart.version

    if expected_version is not None and expected_version != actual:
        raise PolicyViolation(
            "STALE_CART_VERSION",
            "Cart changed. Retrieve its latest version before editing",
        )


def evaluate_state(
    session: Session,
    profile: UserProfile,
    cart: Cart | None,
    state: dict[str, int],
    restrictions: Restrictions,
    *,
    strict: bool,
) -> CartView:
    # Shared lock prevents catalogue reseeding during validation.
    session.execute(text("SELECT pg_advisory_xact_lock_shared(4102026)"))

    budget = tighter_limit(
        authorized_cart_budget(profile, cart),
        restrictions.budget_paise,
    )

    issues = []

    def record_issue(error, dish_id=None):
        if strict:
            raise error

        issues.append(
            CartIssue(
                code=error.code,
                message=error.message,
                dish_id=dish_id,
            )
        )

    if sum(state.values()) > MAX_CART_QUANTITY:
        raise PolicyViolation(
            "CART_QUANTITY_LIMIT",
            "Cart cannot contain more than 100 items",
        )

    if any(quantity < 1 or quantity > 100 for quantity in state.values()):
        raise PolicyViolation("INVALID_QUANTITY", "Invalid item quantity")

    lines = []
    restaurant = None
    eta = None
    total = 0

    if state:
        records = session.execute(
            select(Dish, Restaurant)
            .join(Restaurant, Restaurant.id == Dish.restaurant_id)
            .options(selectinload(Dish.allergens))
            .where(Dish.id.in_(sorted(state)))
            .order_by(Dish.id)
        ).all()

        if len(records) != len(state):
            raise PolicyViolation(
                "DISH_NOT_FOUND",
                "One or more requested dishes do not exist",
            )

        if len({r.id for _, r in records}) != 1:
            raise PolicyViolation(
                "RESTAURANT_MISMATCH",
                "A cart can contain items from only one restaurant",
            )

        restaurant = records[0][1]

        try:
            effective = policy_for_profile(
                session,
                profile,
                requested_diet=restrictions.diet,
                requested_allergens=restrictions.allergens,
                requested_budget_paise=restrictions.budget_paise,
                max_eta_minutes=restrictions.max_eta_minutes,
            )
        except PolicyViolation as error:
            record_issue(error)
            effective = None

        for dish, owner in records:
            allergens = sorted(item.code for item in dish.allergens)
            quantity = state[dish.id]
            line_total = dish.price_paise * quantity

            if effective is not None:
                try:
                    enforce_food_policy(
                        effective,
                        restaurant_city=owner.city,
                        restaurant_open=owner.is_open,
                        veg_type=dish.veg_type,
                        jain_friendly=dish.jain_friendly,
                        allergens=allergens,
                    )
                except PolicyViolation as error:
                    record_issue(error, dish.id)

            lines.append(
                CartLine(
                    dish_id=dish.id,
                    name=dish.name,
                    restaurant_id=owner.id,
                    quantity=quantity,
                    veg_type=dish.veg_type,
                    jain_friendly=dish.jain_friendly,
                    allergens=allergens,
                    unit_price_paise=dish.price_paise,
                    line_total_paise=line_total,
                )
            )

            total += line_total

        # Simulation assumption: dishes prepare concurrently.
        prep = max(dish.prep_minutes for dish, _ in records)

        eta = delivery_eta_minutes(
            prep,
            restaurant.latitude,
            restaurant.longitude,
            profile.latitude,
            profile.longitude,
        )

        if effective is not None:
            for check, value in (
                (enforce_budget, total),
                (enforce_eta, eta),
            ):
                try:
                    check(effective, value)
                except PolicyViolation as error:
                    record_issue(error)

    return CartView(
        cart_id=cart.id if cart is not None else None,
        version=cart.version if cart is not None else 0,
        restaurant=restaurant_view(restaurant) if restaurant else None,
        items=lines,
        total_paise=total,
        total_rupees=total / 100,
        eta_minutes=eta,
        budget_paise=budget,
        checkout_eligible=bool(lines) and not issues,
        requires_additional_approval=requires_additional_approval(total),
        issues=issues,
    )


def save_state(
    session: Session,
    cart: Cart,
    state: dict[str, int],
    restrictions: Restrictions,
    result: CartView,
    *,
    created: bool,
):
    # Existing items must be removed before changing the restaurant.
    session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))

    session.execute(delete(CartAllergen).where(CartAllergen.cart_id == cart.id))

    session.flush()

    cart.restaurant_id = result.restaurant.id if result.restaurant else None
    cart.requested_diet = restrictions.diet
    cart.requested_budget_paise = restrictions.budget_paise
    cart.max_eta_minutes = restrictions.max_eta_minutes

    if not state:
        cart.approved_budget_paise = None
        cart.approved_budget_profile_version = None

    if not created:
        cart.version += 1

    session.flush()

    if state:
        session.execute(
            insert(CartItem.__table__),
            [
                {
                    "cart_id": cart.id,
                    "dish_id": dish_id,
                    "restaurant_id": cart.restaurant_id,
                    "quantity": quantity,
                }
                for dish_id, quantity in state.items()
            ],
        )

    if restrictions.allergens:
        session.execute(
            insert(CartAllergen.__table__),
            [
                {
                    "cart_id": cart.id,
                    "allergen_code": code,
                }
                for code in sorted(restrictions.allergens)
            ],
        )

    return result.model_copy(update={"cart_id": cart.id, "version": cart.version})


def authorize_order_budget(
    session: Session,
    user_id: UUID,
    budget: int,
    expected_version: int,
) -> CartView:
    """Internal trusted authorization, never exposed as an MCP tool."""

    if isinstance(budget, bool) or not 1 <= budget <= 21_474_836:
        raise PolicyViolation("INVALID_BUDGET", "Invalid order budget")

    profile = lock_profile(session, user_id)
    cart, created = lock_cart(session, user_id, create=True)

    check_version(cart, created, expected_version)

    cart.approved_budget_paise = budget * 100
    cart.approved_budget_profile_version = profile.version

    # Replace the monetary limit only. All other constraints remain.
    cart.requested_budget_paise = budget * 100

    if not created:
        cart.version += 1

    session.flush()

    return evaluate_state(
        session,
        profile,
        cart,
        read_cart_state(session, cart),
        read_restrictions(session, cart),
        strict=False,
    )


def add_to_cart(
    session: Session,
    user_id: UUID,
    request: AddToCartRequest,
) -> CartView:
    profile = lock_profile(session, user_id)
    cart, created = lock_cart(session, user_id, create=True)

    check_version(cart, created, request.expected_version)

    state = read_cart_state(session, cart)

    state[request.dish_id] = state.get(request.dish_id, 0) + request.quantity

    restrictions = merge_restrictions(
        read_restrictions(session, cart),
        request.constraints,
    )

    result = evaluate_state(session, profile, cart, state, restrictions, strict=True)

    return save_state(session, cart, state, restrictions, result, created=created)


def update_cart(
    session: Session,
    user_id: UUID,
    request: UpdateCartRequest,
) -> CartView:
    profile = lock_profile(session, user_id)
    cart, _ = lock_cart(session, user_id)

    if cart is None:
        raise PolicyViolation("CART_EMPTY", "No cart exists")

    check_version(cart, False, request.expected_version)

    state = read_cart_state(session, cart)

    restrictions = merge_restrictions(
        read_restrictions(session, cart),
        request.constraints,
    )

    strict = True

    if request.operation == "clear":
        state.clear()
        strict = False
    else:
        if request.dish_id not in state:
            raise PolicyViolation(
                "ITEM_NOT_IN_CART",
                "Requested dish is not in the cart",
            )

        previous = state[request.dish_id]

        if request.operation == "remove":
            del state[request.dish_id]
            strict = False

        elif request.operation == "set_quantity":
            state[request.dish_id] = request.quantity
            strict = request.quantity > previous

        elif request.operation == "replace":
            del state[request.dish_id]

            replacement = request.replacement_dish_id
            quantity = request.quantity or previous

            state[replacement] = state.get(replacement, 0) + quantity

    if not state:
        restrictions = Restrictions()
        cart.approved_budget_paise = None
        cart.approved_budget_profile_version = None

    result = evaluate_state(session, profile, cart, state, restrictions, strict=strict)

    return save_state(session, cart, state, restrictions, result, created=False)


def view_cart(session: Session, user_id: UUID) -> CartView:
    profile = lock_profile(session, user_id, read_only=True)
    cart, _ = lock_cart(session, user_id, read_only=True)

    state = read_cart_state(session, cart) if cart else {}
    restrictions = read_restrictions(session, cart) if cart else Restrictions()

    return evaluate_state(session, profile, cart, state, restrictions, strict=False)
