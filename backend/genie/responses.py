def money(paise):
    return f"INR {paise / 100:,.2f}"


def cart_summary(cart):
    items = cart.get("items", [])

    if not items:
        return "Your cart is empty."

    lines = ["Your cart:"]

    for item in items:
        lines.append(f"- {item['name']} x {item['quantity']}: {money(item['line_total_paise'])}")

    lines.append(f"Total: {money(cart['total_paise'])}")

    if cart.get("eta_minutes") is not None:
        lines.append(f"Estimated delivery: {cart['eta_minutes']} minutes.")

    if not cart.get("checkout_eligible", True):
        lines.append("Checkout is blocked until the cart issues are resolved.")

    return "\n".join(lines)


def preview_summary(preview):
    cart = preview["cart"]

    text = (
        "Please review your order.\n\n"
        + cart_summary(cart)
        + "\n\nReply yes to confirm this order."
    )

    if preview.get("requires_additional_approval"):
        text += "\nBecause this order exceeds INR 2,000, a second confirmation will be required."

    return text


def catalogue_summary(name, data):
    candidates = []

    if name == "search_restaurants":
        for match in data.get("restaurants", []):
            for dish in match.get("matching_dishes", []):
                candidates.append((match["restaurant"]["name"], dish))

    elif name == "get_menu":
        for dish in data.get("dishes", []):
            candidates.append((data["restaurant"]["name"], dish))

    if not candidates:
        return (
            "I couldn't find a dish that satisfies the current constraints. "
            "Would you like to try a different dish or cuisine?"
        )

    lines = ["Here are the matching options:"]

    for restaurant, dish in candidates[:3]:
        lines.append(
            f"- {dish['name']} from {restaurant}: "
            f"{money(dish['price_paise'])}, "
            f"estimated delivery {dish['eta_minutes']} minutes."
        )

    return "\n".join(lines)


def order_summary(data):
    return (
        f"Order {data['order_id']}\nStatus: {data['status']}\nTotal: {money(data['total_paise'])}"
    )


TOOL_ERRORS = {
    "DIET_CONFLICT": "This dish conflicts with your dietary preference.",
    "ALLERGEN_CONFLICT": "This dish conflicts with your allergen restrictions.",
    "BUDGET_EXCEEDED": "The requested cart would exceed your budget.",
    "DELIVERY_DEADLINE_EXCEEDED": "The requested delivery deadline cannot be met.",
    "RESTAURANT_CLOSED": "This restaurant is currently closed.",
    "CART_EMPTY": "Your cart is empty.",
    "ORDER_NOT_FOUND": "I couldn't find that order in your account.",
    "ORDER_CANNOT_CANCEL": "The order can no longer be cancelled.",
    "CANCELLATION_NOT_AUTHORIZED": ("Please explicitly confirm which order you want to cancel."),
    "STALE_CART_VERSION": ("Your cart has changed. Please review the latest cart before editing."),
}


def tool_error_summary(error_code):
    return TOOL_ERRORS.get(
        error_code,
        "I couldn't complete that operation. Please check your cart or try again.",
    )


def compact_tool_result(name, data):
    # Limit model-facing catalogue details while retaining all
    # fields needed to choose an eligible dish.
    dish_fields = {
        "id",
        "restaurant_id",
        "name",
        "veg_type",
        "jain_friendly",
        "spice_level",
        "allergens",
        "price_paise",
        "price_rupees",
        "quantity",
        "line_total_paise",
        "eta_minutes",
        "rating",
    }

    restaurant_fields = {
        "id",
        "name",
        "city",
        "cuisine",
        "rating",
        "is_open",
    }

    def compact(record, fields):
        return {key: value for key, value in record.items() if key in fields}

    if name == "search_restaurants":
        return {
            "matching_dish_count": data["matching_dish_count"],
            "budget_paise": data["budget_paise"],
            "restaurants": [
                {
                    "restaurant": compact(
                        row["restaurant"],
                        restaurant_fields,
                    ),
                    "matching_dishes": [
                        compact(dish, dish_fields) for dish in row["matching_dishes"]
                    ],
                }
                for row in data["restaurants"]
            ],
        }

    if name == "get_menu":
        return {
            "restaurant": compact(
                data["restaurant"],
                restaurant_fields,
            ),
            "dishes": [compact(dish, dish_fields) for dish in data["dishes"]],
            "matching_dish_count": data["matching_dish_count"],
            "budget_paise": data["budget_paise"],
        }

    return data
