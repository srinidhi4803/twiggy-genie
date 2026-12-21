import hashlib
import re
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from backend.models import AccessToken, User

Audience = Literal["api", "mcp"]

PASSWORD_HASHER = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
)

TOKEN_TTL = {
    "api": timedelta(hours=8),
    "mcp": timedelta(hours=2),
}


class AuthError(Exception):
    def __init__(self, code: str, message: str, status: int):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class TokenGrant:
    token: str = field(repr=False)
    expires_at: datetime


@dataclass(frozen=True)
class Principal:
    user_id: UUID
    is_evaluation: bool
    audience: Audience
    token_digest: str = field(repr=False)


def hash_password(password: str) -> str:
    return PASSWORD_HASHER.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return PASSWORD_HASHER.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    return PASSWORD_HASHER.check_needs_rehash(password_hash)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_access_token(
    session: Session,
    user: User,
    audience: Audience,
) -> TokenGrant:
    if not user.is_active:
        raise AuthError("ACCOUNT_INACTIVE", "Account is inactive", 401)

    if audience not in TOKEN_TTL:
        raise ValueError("Invalid token audience")

    token = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    expires_at = now + TOKEN_TTL[audience]

    record = AccessToken(
        token_digest=token_digest(token),
        user_id=user.id,
        audience=audience,
        created_at=now,
        expires_at=expires_at,
    )

    session.add(record)
    session.flush()

    return TokenGrant(token=token, expires_at=expires_at)


def authenticate_token(
    session: Session,
    token: str,
    audience: Audience,
) -> Principal:
    invalid_token = AuthError(
        "INVALID_TOKEN",
        "Invalid or expired access token",
        401,
    )

    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise invalid_token

    digest = token_digest(token)

    result = session.execute(
        select(AccessToken, User)
        .join(User, User.id == AccessToken.user_id)
        .where(
            AccessToken.token_digest == digest,
            AccessToken.audience == audience,
            AccessToken.revoked_at.is_(None),
            AccessToken.expires_at > datetime.now(UTC),
            User.is_active.is_(True),
        )
    ).one_or_none()

    if result is None:
        raise invalid_token

    record, user = result

    return Principal(
        user_id=user.id,
        is_evaluation=user.is_evaluation,
        audience=audience,
        token_digest=record.token_digest,
    )


def revoke_access_token(
    session: Session,
    principal: Principal,
) -> None:
    session.execute(
        update(AccessToken)
        .where(
            AccessToken.token_digest == principal.token_digest,
            AccessToken.user_id == principal.user_id,
            AccessToken.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(UTC))
    )
