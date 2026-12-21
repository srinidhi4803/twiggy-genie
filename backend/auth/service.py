import secrets
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.auth.schemas import EvalTokenRequest, LoginRequest, ProfileInput, SignupRequest
from backend.auth.security import (
    AuthError,
    hash_password,
    issue_access_token,
    password_needs_rehash,
    verify_password,
)
from backend.models import Restaurant, User, UserAllergen, UserProfile

# A dummy hash reduces timing differences for nonexistent accounts.
DUMMY_HASH = hash_password(secrets.token_urlsafe(32))


def city_location(session: Session, city: str):
    row = session.execute(
        select(
            Restaurant.city,
            func.avg(Restaurant.latitude),
            func.avg(Restaurant.longitude),
        )
        .where(func.lower(Restaurant.city) == city.lower())
        .group_by(Restaurant.city)
    ).one_or_none()

    if row is None:
        raise AuthError("UNSUPPORTED_CITY", "City is not supported", 422)

    return row[0], float(row[1]), float(row[2])


def build_profile(request, city, address_line, latitude, longitude):
    return UserProfile(
        diet=request.diet,
        default_budget_paise=request.budget * 100,
        city=city,
        address_line=address_line,
        latitude=latitude,
        longitude=longitude,
        allergens=[UserAllergen(allergen_code=code) for code in request.allergens],
    )


def register_user(session: Session, request: SignupRequest):
    city, _, _ = city_location(session, request.profile.city)

    user = User(
        email=str(request.email).lower(),
        password_hash=hash_password(request.password.get_secret_value()),
        is_evaluation=False,
        profile=build_profile(
            request.profile,
            city,
            request.profile.address_line,
            request.profile.latitude,
            request.profile.longitude,
        ),
    )

    session.add(user)

    try:
        session.flush()
    except IntegrityError as exc:
        if getattr(exc.orig, "sqlstate", None) == "23505":
            raise AuthError(
                "ACCOUNT_EXISTS",
                "An account with this email already exists",
                409,
            ) from None
        raise

    return user


def login_user(session: Session, request: LoginRequest):
    user = session.scalar(select(User).where(User.email == str(request.email).lower()))

    password_hash = user.password_hash if user and user.password_hash else DUMMY_HASH

    password = request.password.get_secret_value()
    valid = verify_password(password, password_hash)

    if user is None or not user.is_active or not user.password_hash or not valid:
        raise AuthError(
            "INVALID_CREDENTIALS",
            "Invalid email or password",
            401,
        )

    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
        session.flush()

    return user


def create_evaluation_user(session: Session, request: EvalTokenRequest):
    city, latitude, longitude = city_location(session, request.city)

    user = User(
        is_evaluation=True,
        profile=build_profile(
            request,
            city,
            f"Evaluation location - {city} centre",
            latitude,
            longitude,
        ),
    )

    session.add(user)
    session.flush()

    return issue_access_token(session, user, "mcp")


def update_profile(
    session: Session,
    user_id: UUID,
    request: ProfileInput,
):
    city, _, _ = city_location(session, request.city)

    profile = session.scalar(
        select(UserProfile).where(UserProfile.user_id == user_id).with_for_update()
    )

    if profile is None:
        raise AuthError("PROFILE_NOT_FOUND", "Profile not found", 404)

    profile.diet = request.diet
    profile.default_budget_paise = request.budget * 100
    profile.city = city
    profile.address_line = request.address_line
    profile.latitude = request.latitude
    profile.longitude = request.longitude
    profile.version += 1

    existing = {item.allergen_code: item for item in profile.allergens}

    profile.allergens = [
        existing[code] if code in existing else UserAllergen(allergen_code=code)
        for code in request.allergens
    ]

    session.flush()

    return profile
