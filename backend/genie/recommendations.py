from backend.catalogue.categories import meal_type_from_query
from backend.genie.plan_state import EntityOption

RECOMMENDATION_LIMIT = 2
NEARBY_RESTAURANT_POOL = 5
DISHES_PER_RESTAURANT = 5


def recommendation_pool(arguments):
    """Fetch a bounded pool without changing eligibility constraints."""

    arguments = dict(arguments)

    arguments["limit"] = NEARBY_RESTAURANT_POOL
    arguments["dishes_per_restaurant"] = DISHES_PER_RESTAURANT

    if arguments.get("sort") not in {"price", "eta", "personalized"}:
        arguments["sort"] = "nearest"

    return arguments


def rank_recommendations(result, requested_sort):
    """Rank only authoritative, already eligible catalogue results."""

    candidates = [(match, dish) for match in result.restaurants for dish in match.matching_dishes]

    personalization = result.personalization if requested_sort == "personalized" else None
    preferences = (
        {entry.dish_id: entry for entry in personalization.ranked_dishes}
        if personalization is not None
        else {}
    )

    def ranking_key(candidate):
        match, dish = candidate

        distance = match.distance_km if match.distance_km is not None else float("inf")

        quality = (
            -dish.rating,
            -match.restaurant.rating,
            distance,
            dish.eta_minutes,
            dish.line_total_paise,
            dish.id,
        )

        if requested_sort == "personalized" and dish.id in preferences:
            return (0, preferences[dish.id].rank, *quality)

        if requested_sort == "personalized":
            return (1, 0, *quality)

        if requested_sort == "price":
            return (dish.line_total_paise, *quality)

        if requested_sort == "eta":
            return (dish.eta_minutes, *quality)

        return quality

    candidates.sort(key=ranking_key)

    options = []
    seen = set()

    for match, dish in candidates:
        if dish.id in seen:
            continue

        seen.add(dish.id)

        distance_label = f" - {match.distance_km:.1f} km" if match.distance_km is not None else ""

        reason_label = ""
        if personalization is not None:
            preference = preferences.get(dish.id)
            if preference is not None and preference.reasons:
                reason_label = f" - {preference.reasons[0]}"
            elif personalization.status == "no_history":
                reason_label = " - No delivered history yet"
            elif personalization.status == "no_matching_history":
                reason_label = " - No matching history"

        options.append(
            EntityOption(
                entity="dish",
                resource_id=dish.id,
                restaurant_id=match.restaurant.id,
                label=(
                    f"{dish.name[:65]} - {match.restaurant.name[:45]}"
                    f" - INR {dish.line_total_paise / 100:.2f}"
                    f" - {dish.rating:.1f}/5 rating"
                    f" - {dish.eta_minutes} min"
                    f"{distance_label}"
                )[: 200 - len(reason_label)]
                + reason_label,
            )
        )

        if len(options) == RECOMMENDATION_LIMIT:
            break

    return options


def alternative_search(arguments, result):
    """Broaden food discovery, never mandatory customer constraints."""

    alternative = dict(arguments)

    query_category = meal_type_from_query(alternative.get("query"))

    if query_category is not None and alternative.get("meal_type") in {None, query_category}:
        alternative["meal_type"] = query_category
        alternative.pop("query")

    status = result.requested_restaurant_status

    notices = {
        "not_found": "That restaurant is not available in your delivery city.",
        "closed": "That restaurant is currently closed.",
        "no_eligible_dishes": ("That restaurant has no dishes matching your requirements."),
    }

    if status in notices:
        notice = notices[status]

        restaurant_name = alternative.pop("restaurant_name", None)
        alternative.pop("restaurant_id", None)

        query = alternative.get("query")

        if restaurant_name and query and query.casefold() == restaurant_name.casefold():
            alternative.pop("query")

        return recommendation_pool(alternative), notice

    if result.matching_dish_count:
        return None, None

    quantity = arguments.get("quantity", 1)

    if quantity > 1:
        notice = (
            f"I couldn't find a matching dish for {quantity} portions "
            f"within your INR {result.budget_paise / 100:.2f} budget "
            "and other requirements."
        )
    else:
        notice = (
            "I couldn't find dishes matching your food request "
            "within your dietary, allergen, budget and delivery requirements."
        )

    # A different food may be offered, but only the customer can select it.
    if alternative.get("query"):
        alternative.pop("query")
    elif alternative.get("cuisine"):
        alternative.pop("cuisine")
    else:
        return None, notice

    return recommendation_pool(alternative), notice
