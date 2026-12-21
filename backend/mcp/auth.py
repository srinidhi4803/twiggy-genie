import re
from contextvars import ContextVar

from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from backend.auth.security import AuthError, Principal, authenticate_token
from backend.db import get_session_factory

_current_principal: ContextVar[Principal | None] = ContextVar(
    "mcp_principal",
    default=None,
)


def verify_bearer(token: str) -> Principal:
    with get_session_factory()() as session:
        return authenticate_token(session, token, "mcp")


def require_principal() -> Principal:
    principal = _current_principal.get()

    if principal is None or principal.audience != "mcp":
        raise AuthError(
            "UNAUTHENTICATED",
            "Authenticated MCP request required",
            401,
        )

    return principal


def unauthorized():
    return JSONResponse(
        status_code=401,
        content={
            "detail": {
                "code": "INVALID_TOKEN",
                "message": "Valid MCP bearer token required",
            }
        },
        headers={
            "WWW-Authenticate": "Bearer",
            "Cache-Control": "no-store",
        },
    )


class BearerMCPGateway:
    """Authenticate every HTTP exchange before it reaches the MCP SDK."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        headers = Headers(scope=scope)

        values = headers.getlist("authorization")

        if len(values) != 1:
            await unauthorized()(scope, receive, send)
            return

        match = re.fullmatch(
            r"(?i:Bearer) ([A-Za-z0-9_-]{43})",
            values[0],
        )

        if match is None:
            await unauthorized()(scope, receive, send)
            return

        try:
            principal = await run_in_threadpool(
                verify_bearer,
                match.group(1),
            )
        except AuthError:
            await unauthorized()(scope, receive, send)
            return
        except SQLAlchemyError:
            response = JSONResponse(
                status_code=503,
                content={"detail": "Authentication service unavailable"},
                headers={"Cache-Control": "no-store"},
            )

            await response(scope, receive, send)
            return

        context_token = _current_principal.set(principal)

        async def send_private(message):
            if message["type"] == "http.response.start":
                headers_out = [
                    (name, value)
                    for name, value in message.get("headers", [])
                    if name.lower() != b"cache-control"
                ]

                headers_out.append((b"cache-control", b"no-store"))

                message = {**message, "headers": headers_out}

            await send(message)

        try:
            await self.app(scope, receive, send_private)
        finally:
            _current_principal.reset(context_token)
