from typing import Literal
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from backend.cart.schemas import (
    AddToCartRequest,
    CartConstraints,
    UpdateCartRequest,
)
from backend.cart.service import (
    Restrictions,
    add_to_cart,
    authorize_order_budget,
    evaluate_state,
    lock_cart,
    lock_profile,
    merge_restrictions,
    read_cart_state,
    read_restrictions,
    update_cart,
)
from backend.config import get_settings
from backend.policies.constraints import (
    HIGH_VALUE_THRESHOLD_PAISE,
    PolicyViolation,
)


class CartChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: Literal["add", "set_quantity"]
    dish_id: str = Field(min_length=1, max_length=16)
    quantity: int = Field(strict=True, ge=1, le=100)
    expected_version: int = Field(ge=0)
    constraints: CartConstraints | None = None


class BudgetQuoteData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    cart_id: UUID | None
    profile_version: int
    change: CartChange
    original_budget_paise: int
    proposed_total_paise: int


class CartBudgetQuote(BaseModel):
    approval_token: str
    original_budget_paise: int
    proposed_total_paise: int
    exact_budget: int
    allow_up_to_2000: bool


def approval_cipher():
    key = get_settings().genie_confirmation_key

    if key is None:
        raise PolicyViolation(
            "BUDGET_APPROVAL_UNAVAILABLE",
            "Budget approval is unavailable",
        )

    return Fernet(key.get_secret_value())


def project_change(session, user_id, change):
    profile = lock_profile(session, user_id)
    cart, _ = lock_cart(session, user_id)

    version = cart.version if cart else 0

    if version != change.expected_version:
        raise PolicyViolation(
            "STALE_CART_VERSION",
            "Cart changed. Please review it again.",
        )

    state = read_cart_state(session, cart) if cart else {}

    restrictions = merge_restrictions(
        read_restrictions(session, cart) if cart else Restrictions(),
        change.constraints,
    )

    if change.operation == "add":
        state[change.dish_id] = state.get(change.dish_id, 0) + change.quantity

    else:
        if change.dish_id not in state:
            raise PolicyViolation(
                "ITEM_NOT_IN_CART",
                "Dish is not in the cart",
            )

        if change.quantity <= state[change.dish_id]:
            raise PolicyViolation(
                "INVALID_QUANTITY",
                "Budget approval is only needed for an increase",
            )

        state[change.dish_id] = change.quantity

    projected = evaluate_state(
        session,
        profile,
        cart,
        state,
        restrictions,
        strict=False,
    )

    # A budget approval cannot override any other restriction.
    for issue in projected.issues:
        if issue.code != "BUDGET_EXCEEDED":
            raise PolicyViolation(issue.code, issue.message)

    return profile, projected


def quote_cart_change(
    session: Session,
    user_id: UUID,
    change: CartChange,
    *,
    cipher=None,
):
    profile, projected = project_change(session, user_id, change)

    if projected.total_paise <= projected.budget_paise:
        return None

    exact_budget = (projected.total_paise + 99) // 100

    if exact_budget > 21_474_836:
        raise PolicyViolation("INVALID_BUDGET", "Order total is too high")

    data = BudgetQuoteData(
        user_id=user_id,
        cart_id=projected.cart_id,
        profile_version=profile.version,
        change=change,
        original_budget_paise=projected.budget_paise,
        proposed_total_paise=projected.total_paise,
    )

    cipher = cipher or approval_cipher()

    token = cipher.encrypt(data.model_dump_json().encode("utf-8")).decode("ascii")

    return CartBudgetQuote(
        approval_token=token,
        original_budget_paise=projected.budget_paise,
        proposed_total_paise=projected.total_paise,
        exact_budget=exact_budget,
        allow_up_to_2000=(projected.total_paise <= HIGH_VALUE_THRESHOLD_PAISE),
    )


def approve_cart_change(
    session: Session,
    user_id: UUID,
    token: str,
    choice: Literal["exact", "up_to_2000"],
    *,
    cipher=None,
):
    cipher = cipher or approval_cipher()

    try:
        data = BudgetQuoteData.model_validate_json(cipher.decrypt(token.encode("ascii"), ttl=300))
    except (InvalidToken, ValueError):
        raise PolicyViolation(
            "INVALID_BUDGET_QUOTE",
            "Budget approval expired or is invalid",
        ) from None

    if data.user_id != user_id:
        raise PolicyViolation(
            "INVALID_BUDGET_QUOTE",
            "Budget approval is invalid",
        )

    with session.begin_nested():
        profile, projected = project_change(
            session,
            user_id,
            data.change,
        )

        if (
            profile.version != data.profile_version
            or projected.cart_id != data.cart_id
            or projected.total_paise != data.proposed_total_paise
            or projected.budget_paise != data.original_budget_paise
        ):
            raise PolicyViolation(
                "STALE_BUDGET_QUOTE",
                "Cart, preferences or prices changed. Review again.",
            )

        if choice == "exact":
            budget = (projected.total_paise + 99) // 100
        elif choice == "up_to_2000" and projected.total_paise <= HIGH_VALUE_THRESHOLD_PAISE:
            budget = HIGH_VALUE_THRESHOLD_PAISE // 100
        else:
            raise PolicyViolation(
                "INVALID_BUDGET_APPROVAL",
                "Invalid budget approval choice",
            )

        updated = authorize_order_budget(
            session,
            user_id,
            budget,
            data.change.expected_version,
        )

        constraints = (data.change.constraints or CartConstraints()).model_copy(
            update={"budget": budget}
        )

        arguments = {
            "dish_id": data.change.dish_id,
            "quantity": data.change.quantity,
            "expected_version": updated.version,
            "constraints": constraints,
        }

        if data.change.operation == "add":
            result = add_to_cart(
                session,
                user_id,
                AddToCartRequest(**arguments),
            )
        else:
            result = update_cart(
                session,
                user_id,
                UpdateCartRequest(
                    operation="set_quantity",
                    **arguments,
                ),
            )

        if result.total_paise != data.proposed_total_paise:
            raise PolicyViolation(
                "STALE_BUDGET_QUOTE",
                "Order total changed. Review again.",
            )

        return result
