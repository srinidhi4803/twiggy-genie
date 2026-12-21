import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass

from mcp import Client
from mcp.client.oauth import BearerAuth
from sqlalchemy import update

from backend.auth.security import issue_access_token, token_digest
from backend.config import get_settings
from backend.db import get_session_factory
from backend.genie.state import (
    GenieError,
    TurnLease,
    database_now,
    fenced_turn,
)
from backend.models import AccessToken, User

EXPECTED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "update_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}

MODEL_TOOLS = EXPECTED_TOOLS - {"place_order"}


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict


def create_turn_token(lease: TurnLease) -> str:
    with get_session_factory().begin() as session:
        fenced_turn(session, lease)

        user = session.get(User, lease.user_id)

        grant = issue_access_token(
            session,
            user,
            "mcp",
        )

        return grant.token


def revoke_turn_token(lease: TurnLease, token: str):
    with get_session_factory().begin() as session:
        session.execute(
            update(AccessToken)
            .where(
                AccessToken.token_digest == token_digest(token),
                AccessToken.user_id == lease.user_id,
                AccessToken.audience == "mcp",
            )
            .values(revoked_at=database_now(session))
        )


@asynccontextmanager
async def connect_for_turn(
    lease: TurnLease,
    *,
    endpoint: str | None = None,
):
    token = await asyncio.to_thread(
        create_turn_token,
        lease,
    )

    try:
        async with Client(
            endpoint or get_settings().genie_mcp_url,
            auth=BearerAuth(token),
            read_timeout_seconds=20,
        ) as client:
            listing = await client.list_tools()

            specifications = {
                tool.name: ToolSpec(
                    name=tool.name,
                    description=tool.description or "",
                    input_schema=tool.input_schema,
                )
                for tool in listing.tools
            }

            if not EXPECTED_TOOLS.issubset(specifications):
                raise GenieError(
                    "MCP_CONTRACT_MISMATCH",
                    "Required commerce tools are unavailable",
                )

            yield client, specifications

    finally:
        await asyncio.to_thread(
            revoke_turn_token,
            lease,
            token,
        )
