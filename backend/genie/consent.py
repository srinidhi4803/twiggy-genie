import secrets
import unicodedata
from dataclasses import dataclass, field
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.auth.security import token_digest
from backend.config import get_settings
from backend.genie.state import (
    GenieError,
    TurnLease,
    append_locked_event,
    database_now,
    fenced_turn,
)
from backend.models import Cart, CheckoutConfirmation, GenieCheckout, GenieTurn, UserProfile
from backend.models.genie import ACTIVE_CHECKOUT_STATES
from backend.orders.schemas import PreviewOrderResponse

APPROVAL_PHRASES = {
    "yes",
    "yes please",
    "yes, please",
    "confirm",
    "confirm order",
    "place the order",
    "yes, place the order",
    "go ahead",
    "haan",
    "haan please",
    "haan karo",
}

DECLINE_PHRASES = {
    "no",
    "no thanks",
    "cancel checkout",
    "don't place the order",
    "do not place the order",
    "nahi",
    "nahin",
}


@dataclass(frozen=True)
class ConsentDecision:
    status: str
    checkout_id: UUID | None = None
    preview: dict | None = None


@dataclass(frozen=True)
class CheckoutAuthorization:
    checkout_id: UUID
    confirmation_id: str = field(repr=False)
    requires_high_value_approval: bool


def get_confirmation_cipher() -> Fernet:
    key = get_settings().genie_confirmation_key

    if key is None:
        raise GenieError(
            "GENIE_KEY_NOT_CONFIGURED",
            "Genie confirmation encryption is not configured",
        )

    try:
        return Fernet(key.get_secret_value())
    except ValueError:
        raise GenieError(
            "GENIE_KEY_INVALID",
            "Genie confirmation encryption key is invalid",
        ) from None


def normalized_message(message: str | None) -> str:
    text = unicodedata.normalize(
        "NFKC",
        message or "",
    ).casefold()

    return " ".join(text.strip().rstrip(".!").split())


def active_checkout(session: Session, user_id: UUID):
    return session.scalar(
        select(GenieCheckout)
        .where(
            GenieCheckout.user_id == user_id,
            GenieCheckout.status.in_(ACTIVE_CHECKOUT_STATES),
        )
        .with_for_update()
    )


def close_checkout(record: GenieCheckout, status: str, now):
    record.status = status
    record.confirmation_ciphertext = None
    record.closed_at = now


def decision(record: GenieCheckout) -> ConsentDecision:
    return ConsentDecision(
        status=record.status,
        checkout_id=record.id,
        preview=record.preview,
    )


def confirmation_is_current(
    session: Session,
    confirmation: CheckoutConfirmation,
) -> bool:
    cart = session.get(Cart, confirmation.cart_id)
    profile = session.get(UserProfile, confirmation.user_id)

    return (
        confirmation.consumed_at is None
        and cart is not None
        and profile is not None
        and cart.user_id == confirmation.user_id
        and cart.version == confirmation.cart_version
        and profile.version == confirmation.profile_version
    )


def commerce_confirmation(session: Session, record: GenieCheckout):
    confirmation = session.get(
        CheckoutConfirmation,
        record.confirmation_digest,
    )

    if confirmation is None or confirmation.user_id != record.user_id:
        raise GenieError(
            "INVALID_CONFIRMATION",
            "Checkout confirmation not found",
        )

    return confirmation


def record_preview(
    session: Session,
    lease: TurnLease,
    preview: PreviewOrderResponse,
    *,
    cipher: Fernet | None = None,
):
    _, turn = fenced_turn(session, lease)

    now = database_now(session)

    digest = token_digest(preview.confirmation_id)

    confirmation = session.get(CheckoutConfirmation, digest)

    if confirmation is None or confirmation.user_id != lease.user_id:
        raise GenieError(
            "INVALID_CONFIRMATION",
            "Preview does not belong to this user",
        )

    snapshot = confirmation.snapshot

    if (
        confirmation.expires_at <= now
        or not confirmation_is_current(session, confirmation)
        or preview.expires_at != confirmation.expires_at
        or preview.cart.cart_id != confirmation.cart_id
        or preview.cart.version != confirmation.cart_version
        or preview.cart.total_paise != confirmation.total_paise
        or preview.city != snapshot["city"]
        or preview.delivery_address != snapshot["delivery_address"]
        or preview.cart.eta_minutes != snapshot["eta_minutes"]
        or preview.cart.budget_paise != snapshot["budget_paise"]
        or preview.requires_additional_approval != confirmation.requires_high_value_approval
        or not preview.cart.checkout_eligible
        or preview.cart.restaurant is None
        or preview.cart.restaurant.id != snapshot["restaurant_id"]
        or preview.cart.restaurant.name != snapshot["restaurant_name"]
        or [item.model_dump(mode="json") for item in preview.cart.items] != snapshot["items"]
    ):
        raise GenieError(
            "PREVIEW_MISMATCH",
            "Preview no longer matches the authoritative checkout",
        )

    previous = active_checkout(session, lease.user_id)

    if previous is not None:
        if previous.status in {"AUTHORIZED", "SUBMITTING", "UNKNOWN"}:
            raise GenieError(
                "CHECKOUT_RECOVERY_REQUIRED",
                "Previous checkout must be resolved first",
            )

        close_checkout(previous, "INVALIDATED", now)
        session.flush()

    cipher = cipher or get_confirmation_cipher()

    safe_preview = preview.model_dump(
        mode="json",
        exclude={"confirmation_id"},
    )

    record = GenieCheckout(
        conversation_id=lease.conversation_id,
        user_id=lease.user_id,
        preview_turn_id=turn.id,
        confirmation_digest=digest,
        confirmation_ciphertext=cipher.encrypt(preview.confirmation_id.encode("ascii")).decode(
            "ascii"
        ),
        preview=safe_preview,
        total_paise=confirmation.total_paise,
        requires_high_value_approval=confirmation.requires_high_value_approval,
        status="AWAITING_CONFIRMATION",
        created_at=now,
        expires_at=confirmation.expires_at,
    )

    session.add(record)
    session.flush()

    append_locked_event(
        session,
        turn,
        "checkout_preview",
        {
            "checkout_id": str(record.id),
            "preview": safe_preview,
        },
    )

    return decision(record)


def apply_user_consent(
    session: Session,
    lease: TurnLease,
) -> ConsentDecision:
    _, turn = fenced_turn(session, lease)

    now = database_now(session)

    record = active_checkout(session, lease.user_id)

    if turn.action == "PREVIEW_CHECKOUT":
        if record is not None:
            if record.status in {"AUTHORIZED", "SUBMITTING", "UNKNOWN"}:
                raise GenieError(
                    "CHECKOUT_RECOVERY_REQUIRED",
                    "Previous checkout outcome must be reconciled",
                )

            close_checkout(record, "INVALIDATED", now)
            session.flush()

        return ConsentDecision(status="NONE")

    explicit_action = turn.action != "MESSAGE"

    message = normalized_message(turn.user_message)

    approval = turn.action in {"CONFIRM_CHECKOUT", "CONFIRM_HIGH_VALUE"} or (
        turn.action == "MESSAGE" and message in APPROVAL_PHRASES
    )

    refusal = turn.action == "DECLINE_CHECKOUT" or (
        turn.action == "MESSAGE" and message in DECLINE_PHRASES
    )

    if record is None or record.conversation_id != lease.conversation_id:
        if explicit_action:
            raise GenieError(
                "CHECKOUT_NOT_FOUND",
                "Checkout not found in this conversation",
            )

        return ConsentDecision(status="NO_PENDING_CHECKOUT" if approval else "NONE")

    if turn.target_checkout_id is not None and turn.target_checkout_id != record.id:
        raise GenieError(
            "CHECKOUT_NOT_FOUND",
            "Checkout reference does not match the pending preview",
        )

    if record.status in {"SUBMITTING", "UNKNOWN"}:
        raise GenieError(
            "CHECKOUT_RECOVERY_REQUIRED",
            "Previous checkout outcome must be reconciled",
        )

    if record.expires_at <= now:
        close_checkout(record, "EXPIRED", now)
        session.flush()

        return decision(record)

    confirmation = commerce_confirmation(session, record)

    if not confirmation_is_current(session, confirmation):
        close_checkout(record, "INVALIDATED", now)
        session.flush()

        return decision(record)

    if record.status == "AUTHORIZED":
        approving_turn_id = (
            record.second_approval_turn_id
            if record.requires_high_value_approval
            else record.first_approval_turn_id
        )

        if approving_turn_id == turn.id:
            return decision(record)

        close_checkout(record, "INVALIDATED", now)
        session.flush()

        return decision(record)

    preview_turn = session.get(
        GenieTurn,
        record.preview_turn_id,
    )

    if turn.id == record.preview_turn_id or preview_turn.status != "COMPLETED":
        raise GenieError(
            "APPROVAL_TURN_CONFLICT",
            "Approval must follow a completed preview turn",
        )

    if refusal:
        close_checkout(record, "DECLINED", now)
        session.flush()

        return decision(record)

    if not approval:
        close_checkout(record, "INVALIDATED", now)
        session.flush()

        return decision(record)

    if record.status == "AWAITING_CONFIRMATION":
        if turn.action == "CONFIRM_HIGH_VALUE" or turn.turn_number != preview_turn.turn_number + 1:
            raise GenieError(
                "APPROVAL_TURN_CONFLICT",
                "Approve the latest preview first",
            )

        record.first_approval_turn_id = turn.id

        if record.requires_high_value_approval:
            record.status = "AWAITING_HIGH_VALUE_CONFIRMATION"

            append_locked_event(
                session,
                turn,
                "confirmation_required",
                {
                    "checkout_id": str(record.id),
                    "reason": "HIGH_VALUE_ORDER",
                    "total_paise": record.total_paise,
                },
            )

        else:
            record.status = "AUTHORIZED"

    elif record.status == "AWAITING_HIGH_VALUE_CONFIRMATION":
        if record.first_approval_turn_id == turn.id:
            return decision(record)

        first_turn = session.get(
            GenieTurn,
            record.first_approval_turn_id,
        )

        if (
            turn.action == "CONFIRM_CHECKOUT"
            or first_turn.status != "COMPLETED"
            or turn.turn_number != first_turn.turn_number + 1
        ):
            raise GenieError(
                "APPROVAL_TURN_CONFLICT",
                "A distinct second confirmation is required",
            )

        record.second_approval_turn_id = turn.id
        record.status = "AUTHORIZED"

    session.flush()

    return decision(record)


def require_authorized_checkout(
    session: Session,
    lease: TurnLease,
    checkout_id: UUID,
    *,
    cipher: Fernet | None = None,
) -> CheckoutAuthorization:
    _, turn = fenced_turn(session, lease)

    record = active_checkout(session, lease.user_id)

    if (
        record is None
        or record.id != checkout_id
        or record.conversation_id != lease.conversation_id
        or record.status != "AUTHORIZED"
    ):
        raise GenieError(
            "CHECKOUT_NOT_AUTHORIZED",
            "The current checkout has not been authorized",
        )

    approving_turn_id = (
        record.second_approval_turn_id
        if record.requires_high_value_approval
        else record.first_approval_turn_id
    )

    if approving_turn_id != turn.id:
        raise GenieError(
            "CHECKOUT_NOT_AUTHORIZED",
            "Authorization belongs to another turn",
        )

    confirmation = commerce_confirmation(session, record)

    if record.expires_at <= database_now(session) or not confirmation_is_current(
        session, confirmation
    ):
        raise GenieError(
            "STALE_CONFIRMATION",
            "Checkout must be previewed again",
        )

    cipher = cipher or get_confirmation_cipher()

    try:
        raw_confirmation = cipher.decrypt(record.confirmation_ciphertext.encode("ascii")).decode(
            "ascii"
        )
    except (InvalidToken, UnicodeError):
        raise GenieError(
            "CONFIRMATION_SECRET_INVALID",
            "Unable to recover checkout confirmation",
        ) from None

    if not secrets.compare_digest(
        token_digest(raw_confirmation),
        record.confirmation_digest,
    ):
        raise GenieError(
            "CONFIRMATION_SECRET_INVALID",
            "Checkout confirmation integrity check failed",
        )

    return CheckoutAuthorization(
        checkout_id=record.id,
        confirmation_id=raw_confirmation,
        requires_high_value_approval=record.requires_high_value_approval,
    )
