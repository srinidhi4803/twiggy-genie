from mcp.server.mcpserver.exceptions import ToolError
from starlette.concurrency import run_in_threadpool

from backend.auth.security import AuthError
from backend.db import get_session_factory
from backend.mcp.auth import require_principal
from backend.policies.constraints import PolicyViolation


def execute_transaction(service, user_id, args, kwargs):
    with get_session_factory().begin() as session:
        return service(session, user_id, *args, **kwargs)


async def execute_tool(service, *args, **kwargs):
    """Call a commerce service with the authenticated request identity."""

    try:
        principal = require_principal()

        return await run_in_threadpool(
            execute_transaction,
            service,
            principal.user_id,
            args,
            kwargs,
        )

    except (AuthError, PolicyViolation) as exc:
        raise ToolError(f"{exc.code}: {exc.message}") from None
