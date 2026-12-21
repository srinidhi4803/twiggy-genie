from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.auth.schemas import (
    EvalTokenRequest,
    LoginRequest,
    ProfileInput,
    SignupRequest,
)
from backend.auth.security import (
    AuthError,
    Principal,
    TokenGrant,
    authenticate_token,
    issue_access_token,
    revoke_access_token,
)
from backend.auth.service import (
    create_evaluation_user,
    login_user,
    register_user,
    update_profile,
)
from backend.db import get_db
from backend.models import User, UserProfile

router = APIRouter(prefix="/api", tags=["Authentication"])

bearer = HTTPBearer(auto_error=False)

Database = Annotated[Session, Depends(get_db)]


class TokenResponse(BaseModel):
    token: str
    token_type: str = "bearer"
    expires_at: datetime


class EvalTokenResponse(BaseModel):
    token: str


class ProfileResponse(BaseModel):
    diet: str
    allergens: list[str]
    city: str
    budget: int
    address_line: str
    latitude: float
    longitude: float
    version: int


class UserResponse(BaseModel):
    user_id: UUID
    email: str | None
    profile: ProfileResponse


def serialize_profile(profile: UserProfile) -> ProfileResponse:
    return ProfileResponse(
        diet=profile.diet,
        allergens=sorted(item.allergen_code for item in profile.allergens),
        city=profile.city,
        budget=profile.default_budget_paise // 100,
        address_line=profile.address_line,
        latitude=profile.latitude,
        longitude=profile.longitude,
        version=profile.version,
    )


def no_cache(response: Response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


def token_response(grant: TokenGrant, response: Response):
    no_cache(response)

    return TokenResponse(
        token=grant.token,
        expires_at=grant.expires_at,
    )


def require_api_principal(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(bearer),
    ],
    session: Database,
) -> Principal:
    if credentials is None:
        raise AuthError(
            "AUTHENTICATION_REQUIRED",
            "Bearer token required",
            401,
        )

    return authenticate_token(session, credentials.credentials, "api")


Authenticated = Annotated[Principal, Depends(require_api_principal)]


@router.post("/auth/signup", response_model=TokenResponse, status_code=201)
def signup(request: SignupRequest, response: Response, session: Database):
    with session.begin():
        user = register_user(session, request)
        grant = issue_access_token(session, user, "api")

    return token_response(grant, response)


@router.post("/auth/login", response_model=TokenResponse)
def login(request: LoginRequest, response: Response, session: Database):
    with session.begin():
        user = login_user(session, request)
        grant = issue_access_token(session, user, "api")

    return token_response(grant, response)


@router.get("/auth/me", response_model=UserResponse)
def me(principal: Authenticated, session: Database):
    user = session.get(User, principal.user_id)

    if user is None or user.profile is None:
        raise AuthError("PROFILE_NOT_FOUND", "Profile not found", 404)

    return UserResponse(
        user_id=user.id,
        email=user.email,
        profile=serialize_profile(user.profile),
    )


@router.put("/auth/profile", response_model=ProfileResponse)
def edit_profile(
    request: ProfileInput,
    principal: Authenticated,
    session: Database,
):
    profile = update_profile(session, principal.user_id, request)
    result = serialize_profile(profile)
    session.commit()

    return result


@router.post("/auth/mcp-token", response_model=TokenResponse)
def create_mcp_token(
    response: Response,
    principal: Authenticated,
    session: Database,
):
    user = session.get(User, principal.user_id)

    if user is None:
        raise AuthError("INVALID_TOKEN", "Invalid token", 401)

    grant = issue_access_token(session, user, "mcp")
    session.commit()

    return token_response(grant, response)


@router.post("/auth/logout", status_code=204)
def logout(principal: Authenticated, session: Database):
    revoke_access_token(session, principal)
    session.commit()

    return Response(status_code=204)


@router.post("/eval/token", response_model=EvalTokenResponse)
def evaluation_token(
    request: EvalTokenRequest,
    response: Response,
    session: Database,
):
    with session.begin():
        grant = create_evaluation_user(session, request)

    no_cache(response)

    return EvalTokenResponse(token=grant.token)


async def auth_error_handler(_request: Request, exc: AuthError):
    headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else {}

    return JSONResponse(
        status_code=exc.status,
        content={
            "detail": {
                "code": exc.code,
                "message": exc.message,
            }
        },
        headers=headers,
    )


async def validation_error_handler(
    _request: Request,
    exc: RequestValidationError,
):
    # Do not reflect raw input values, including passwords.
    errors = [
        {
            "loc": list(error["loc"]),
            "msg": error["msg"],
            "type": error["type"],
        }
        for error in exc.errors()
    ]

    return JSONResponse(
        status_code=422,
        content={"detail": errors},
    )


def install_auth_routes(app: FastAPI):
    app.include_router(router)
    app.add_exception_handler(AuthError, auth_error_handler)
    app.add_exception_handler(
        RequestValidationError,
        validation_error_handler,
    )
