from datetime import UTC, datetime, timedelta

import pytest

from backend.auth.security import (
    AuthError,
    authenticate_token,
    hash_password,
    issue_access_token,
    revoke_access_token,
    token_digest,
    verify_password,
)
from backend.db import get_session_factory
from backend.models import AccessToken, User


def test_password_hashing():
    password = "TestPassword-OnlyForTests-123"

    first = hash_password(password)
    second = hash_password(password)

    assert first != password
    assert first != second
    assert first.startswith("$argon2id$")
    assert verify_password(password, first)
    assert not verify_password("wrong-password", first)


def test_scoped_token_and_revocation():
    with get_session_factory()() as session:
        try:
            user = User(is_evaluation=True)
            session.add(user)
            session.flush()

            api = issue_access_token(session, user, "api")
            mcp = issue_access_token(session, user, "mcp")

            assert api.token != mcp.token
            assert session.get(AccessToken, api.token) is None
            assert session.get(AccessToken, token_digest(api.token)) is not None

            principal = authenticate_token(session, mcp.token, "mcp")
            assert principal.user_id == user.id

            with pytest.raises(AuthError):
                authenticate_token(session, mcp.token, "api")

            with pytest.raises(AuthError):
                authenticate_token(session, "invalid-token", "mcp")

            revoke_access_token(session, principal)

            with pytest.raises(AuthError):
                authenticate_token(session, mcp.token, "mcp")

            assert authenticate_token(session, api.token, "api").user_id == user.id

        finally:
            session.rollback()


def test_expired_token_rejected():
    with get_session_factory()() as session:
        try:
            user = User(is_evaluation=True)
            session.add(user)
            session.flush()

            grant = issue_access_token(session, user, "mcp")
            record = session.get(AccessToken, token_digest(grant.token))

            now = datetime.now(UTC)
            record.created_at = now - timedelta(hours=2)
            record.expires_at = now - timedelta(hours=1)
            session.flush()

            with pytest.raises(AuthError):
                authenticate_token(session, grant.token, "mcp")

        finally:
            session.rollback()


def test_inactive_user_rejected():
    with get_session_factory()() as session:
        try:
            user = User(is_evaluation=True)
            session.add(user)
            session.flush()

            grant = issue_access_token(session, user, "mcp")

            user.is_active = False
            session.flush()

            with pytest.raises(AuthError):
                authenticate_token(session, grant.token, "mcp")

            with pytest.raises(AuthError):
                issue_access_token(session, user, "mcp")

        finally:
            session.rollback()
