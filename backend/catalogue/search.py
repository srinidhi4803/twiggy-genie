from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import BigInteger, cast, exists, func, select
from sqlalchemy.orm import Session, selectinload

from backend.catalogue.categories import (
    dish_matches_meal_type,
    meal_type_from_query,
)
from backend.catalogue.personalization import personalize_candidates, visible_summary
from backend.catalogue.query_normalization import normalize_generic_filters
from backend.catalogue.schemas import (
    AppliedCartConstraints,
    DishView,
    MenuResult,
    RestaurantMatch,
    RestaurantView,
    SearchFilters,
    SearchResult,
)
from backend.input_normalization import food_tokens, normalize_cuisine
from backend.models import Dish, Restaurant, dish_allergens
from backend.policies.constraints import (
    PolicyViolation,
    enforce_budget,
    enforce_eta,
    enforce_food_policy,
)
from backend.policies.eta import delivery_eta_minutes, distance_km
from backend.policies.profile import get_user_profile, policy_for_profile


@dataclass(frozen=True)
class RankedCandidate:
    restaurant: Restaurant
    dish: DishView
    relevance: int
    distance_km: float


def restaurant_view(restaurant: Restaurant) -> RestaurantView:
    return RestaurantView(
        id=restaurant.id,
        name=restaurant.name,
        city=restaurant.city,
        cuisine=restaurant.cuisine,
        rating=restaurant.rating,
        open_hours=restaurant.open_hours,
        is_open=restaurant.is_open,
        price_band=restaurant.price_band,
    )


def tokenize(value: str) -> list[str]:
    return food_tokens(value)


def relevance_score(query: str | None, dish: Dish, restaurant: Restaurant):
    if query is None:
        return 0

    tokens = tokenize(query)
    dish_tokens = tokenize(dish.name)
    restaurant_tokens = tokenize(restaurant.name)
    cuisine_tokens = tokenize(restaurant.cuisine)

    # Broad query may match any one field, but must not assemble a nonexistent
    # food from one word in a dish name and another in a restaurant name.
    if not any(
        set(tokens).issubset(field) for field in (dish_tokens, restaurant_tokens, cuisine_tokens)
    ):
        return None

    score = (
        10 * sum(token in dish_tokens for token in tokens)
        + 5 * sum(token in restaurant_tokens for token in tokens)
        + 2 * sum(token in cuisine_tokens for token in tokens)
    )

    phrase = " ".join(tokens)
    dish_text = " ".join(dish_tokens)
    restaurant_text = " ".join(restaurant_tokens)

    if f" {phrase} " in f" {dish_text} " or f" {phrase} " in f" {restaurant_text} ":
        score += 20

    return score


def ranking_key(candidate: RankedCandidate, sort: str):
    dish = candidate.dish

    base = (
        -candidate.relevance,
        -dish.rating,
        -candidate.restaurant.rating,
        dish.eta_minutes,
        dish.line_total_paise,
        dish.id,
    )

    if sort == "nearest":
        return (
            candidate.distance_km,
            -candidate.restaurant.rating,
            -dish.rating,
            *base,
        )

    if sort == "price":
        return (dish.line_total_paise, *base)

    if sort == "eta":
        return (dish.eta_minutes, *base)

    if sort == "rating":
        return (-dish.rating, *base)

    return base


def eligible_candidates(
    session: Session,
    user_id: UUID,
    filters: SearchFilters,
    *,
    price_quote=False,
):
    filters = normalize_generic_filters(filters)
    profile = get_user_profile(session, user_id)

    effective = policy_for_profile(
        session,
        profile,
        requested_diet=filters.diet,
        requested_allergens=filters.allergens,
        requested_budget_paise=(filters.budget * 100 if filters.budget is not None else None),
        max_eta_minutes=filters.max_eta_minutes,
        price_quote=price_quote,
        respect_cart=filters.respect_cart,
    )

    # Hard filtering in SQL before any recommendation ranking.
    statement = (
        select(Dish, Restaurant)
        .join(Restaurant, Restaurant.id == Dish.restaurant_id)
        .options(selectinload(Dish.allergens))
        .where(
            Restaurant.city == effective.city,
            Restaurant.is_open.is_(True),
            Dish.veg_type.in_(sorted(effective.allowed_veg_types)),
            Dish.price_paise <= effective.budget_paise // filters.quantity,
        )
    )

    if effective.require_jain:
        statement = statement.where(Dish.jain_friendly.is_(True))

    if effective.excluded_allergens:
        statement = statement.where(
            ~exists(
                select(1).where(
                    dish_allergens.c.dish_id == Dish.id,
                    dish_allergens.c.allergen_code.in_(sorted(effective.excluded_allergens)),
                )
            )
        )

    if filters.restaurant_id:
        statement = statement.where(Restaurant.id == filters.restaurant_id)

    if filters.restaurant_name:
        statement = statement.where(func.lower(Restaurant.name) == filters.restaurant_name.lower())

    if filters.cuisine:
        normalized_cuisine = normalize_cuisine(filters.cuisine)

        catalogue_cuisine = func.btrim(
            func.regexp_replace(
                func.lower(Restaurant.cuisine),
                r"[\s_-]+",
                " ",
                "g",
            )
        )

        statement = statement.where(catalogue_cuisine == normalized_cuisine)

    if filters.max_price is not None:
        statement = statement.where(Dish.price_paise <= filters.max_price * 100)

    # Monetary comparison filters are independent of spending caps.
    # Compare integer paise before ranking, including the requested quantity.
    for field, expression, lower in (
        ("min_total_paise", cast(Dish.price_paise, BigInteger) * filters.quantity, True),
        ("max_total_paise", cast(Dish.price_paise, BigInteger) * filters.quantity, False),
        ("min_unit_paise", Dish.price_paise, True),
        ("max_unit_paise", Dish.price_paise, False),
    ):
        bound = getattr(filters, field)
        if bound is not None:
            statement = statement.where(expression >= bound if lower else expression <= bound)

    if filters.min_rating is not None:
        statement = statement.where(Restaurant.rating >= filters.min_rating)

    if filters.min_dish_rating is not None:
        statement = statement.where(Dish.rating >= filters.min_dish_rating)

    if filters.spice_min is not None:
        statement = statement.where(Dish.spice_level >= filters.spice_min)

    if filters.spice_max is not None:
        statement = statement.where(Dish.spice_level <= filters.spice_max)

    candidates = []
    query_category = meal_type_from_query(filters.query)

    for dish, restaurant in session.execute(statement):
        # Named-food matching must never borrow words from restaurant/cuisine names.
        if filters.dish_query and not set(tokenize(filters.dish_query)).issubset(
            tokenize(dish.name)
        ):
            continue

        if filters.meal_type and not dish_matches_meal_type(dish.name, filters.meal_type):
            continue

        if query_category and not dish_matches_meal_type(dish.name, query_category):
            continue
        allergens = sorted(item.code for item in dish.allergens)

        eta = delivery_eta_minutes(
            dish.prep_minutes,
            restaurant.latitude,
            restaurant.longitude,
            profile.latitude,
            profile.longitude,
        )

        total = dish.price_paise * filters.quantity

        # Independent policy validation before ranking.
        try:
            enforce_food_policy(
                effective,
                restaurant_city=restaurant.city,
                restaurant_open=restaurant.is_open,
                veg_type=dish.veg_type,
                jain_friendly=dish.jain_friendly,
                allergens=allergens,
            )

            enforce_budget(effective, total)
            enforce_eta(effective, eta)

        except PolicyViolation:
            continue

        relevance = relevance_score(
            None if query_category else filters.query,
            dish,
            restaurant,
        )

        if relevance is None:
            continue

        candidates.append(
            RankedCandidate(
                restaurant=restaurant,
                relevance=relevance,
                distance_km=distance_km(
                    restaurant.latitude,
                    restaurant.longitude,
                    profile.latitude,
                    profile.longitude,
                ),
                dish=DishView(
                    id=dish.id,
                    restaurant_id=restaurant.id,
                    name=dish.name,
                    veg_type=dish.veg_type,
                    jain_friendly=dish.jain_friendly,
                    spice_level=dish.spice_level,
                    allergens=allergens,
                    price_paise=dish.price_paise,
                    price_rupees=dish.price_paise / 100,
                    quantity=filters.quantity,
                    line_total_paise=total,
                    prep_minutes=dish.prep_minutes,
                    eta_minutes=eta,
                    rating=dish.rating,
                ),
            )
        )

    candidates.sort(key=lambda item: ranking_key(item, filters.sort))

    return candidates, effective


def requested_restaurant_status(
    session: Session,
    city: str,
    filters: SearchFilters,
    has_candidates: bool,
):
    if not (filters.restaurant_id or filters.restaurant_name):
        return None

    if has_candidates:
        return "available"

    statement = select(Restaurant.is_open).where(Restaurant.city == city)

    if filters.restaurant_id:
        statement = statement.where(Restaurant.id == filters.restaurant_id)

    if filters.restaurant_name:
        statement = statement.where(func.lower(Restaurant.name) == filters.restaurant_name.lower())

    availability = session.scalars(statement).all()

    if not availability:
        return "not_found"

    if not any(availability):
        return "closed"

    return "no_eligible_dishes"


def constraints_to_carry(effective):
    if effective.require_jain:
        diet = "jain"
    elif effective.allowed_veg_types == frozenset({"veg"}):
        diet = "veg"
    elif effective.allowed_veg_types == frozenset({"veg", "egg"}):
        diet = "eggetarian"
    else:
        diet = "nonveg"

    return AppliedCartConstraints(
        diet=diet,
        allergens=sorted(effective.excluded_allergens),
        budget=effective.budget_paise // 100,
        max_eta_minutes=effective.max_eta_minutes,
    )


def search_restaurants(
    session: Session,
    user_id: UUID,
    filters: SearchFilters,
) -> SearchResult:
    candidates, effective = eligible_candidates(session, user_id, filters)
    candidates, personalization = personalize_candidates(session, user_id, candidates, filters.sort)

    groups = {}

    for candidate in candidates:
        groups.setdefault(candidate.restaurant.id, []).append(candidate)

    restaurants = [
        RestaurantMatch(
            restaurant=restaurant_view(group[0].restaurant),
            distance_km=round(group[0].distance_km, 3),
            matching_dishes=[item.dish for item in group[: filters.dishes_per_restaurant]],
            matched_dish_count=len(group),
        )
        for group in list(groups.values())[: filters.limit]
    ]

    return SearchResult(
        requested_restaurant_status=requested_restaurant_status(
            session,
            effective.city,
            filters,
            bool(candidates),
        ),
        restaurants=restaurants,
        matching_restaurant_count=len(groups),
        matching_dish_count=len(candidates),
        budget_paise=effective.budget_paise,
        constraints_to_carry=constraints_to_carry(effective),
        personalization=visible_summary(
            personalization,
            (dish.id for match in restaurants for dish in match.matching_dishes),
        ),
    )


def get_menu(
    session: Session,
    user_id: UUID,
    restaurant_id: str,
    filters: SearchFilters | None = None,
) -> MenuResult:
    profile = get_user_profile(session, user_id)
    restaurant = session.get(Restaurant, restaurant_id)

    if restaurant is None or restaurant.city != profile.city:
        raise PolicyViolation(
            "RESTAURANT_NOT_FOUND",
            "Restaurant is not available in the delivery city",
        )

    filters = filters or SearchFilters(limit=50)
    filters = filters.model_copy(update={"restaurant_id": restaurant_id})

    candidates, effective = eligible_candidates(session, user_id, filters)
    candidates, personalization = personalize_candidates(session, user_id, candidates, filters.sort)

    return MenuResult(
        restaurant=restaurant_view(restaurant),
        dishes=[candidate.dish for candidate in candidates[: filters.limit]],
        matching_dish_count=len(candidates),
        budget_paise=effective.budget_paise,
        constraints_to_carry=constraints_to_carry(effective),
        personalization=visible_summary(
            personalization, (item.dish.id for item in candidates[: filters.limit])
        ),
    )
