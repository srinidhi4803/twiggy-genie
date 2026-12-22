import asyncio
import json
import logging
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    Header,
    Query,
    Request,
    Response,
)
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select

from backend.auth.router import bearer, no_cache
from backend.auth.security import (
    AuthError,
    Principal,
    authenticate_token,
)
from backend.db import get_session_factory
from backend.genie.api_schemas import (
    ConversationHistory,
    ConversationView,
    EventView,
    TurnAccepted,
    TurnView,
)
from backend.genie.controller import run_turn
from backend.genie.recovery import recover_expired_turn
from backend.genie.schemas import TurnRequest
from backend.genie.state import (
    GenieError,
    begin_turn,
    create_conversation,
    database_now,
    list_conversations,
    lock_user,
    owned_conversation,
    owned_turn,
    read_events,
    read_turns,
)
from backend.genie.workspace import WorkspaceView, read_workspace
from backend.models import GenieTurn

router = APIRouter(prefix="/api/genie", tags=["Genie"])
logger = logging.getLogger(__name__)


class TurnTaskRegistry:
    def __init__(self, limit=8):
        self.limit = limit
        self.active_count = 0
        self.tasks = set()

    def reserve(self):
        if self.active_count >= self.limit:
            raise GenieError(
                "GENIE_CAPACITY_REACHED",
                "Genie is busy. Please try again shortly.",
            )

        self.active_count += 1

    def release(self):
        self.active_count -= 1

    def start(self, lease):
        task = asyncio.create_task(run_turn(lease))
        self.tasks.add(task)

        def completed(finished):
            self.tasks.discard(finished)
            self.release()

            if not finished.cancelled():
                error = finished.exception()

                if error is not None:
                    logger.error(
                        "Genie execution ended unexpectedly: %s",
                        type(error).__name__,
                    )

        task.add_done_callback(completed)

    async def shutdown(self):
        tasks = list(self.tasks)

        for task in tasks:
            task.cancel()

        if tasks:
            await asyncio.gather(
                *tasks,
                return_exceptions=True,
            )


Credentials = Annotated[
    HTTPAuthorizationCredentials | None,
    Depends(bearer),
]


def raw_token(credentials):
    if credentials is None:
        raise AuthError(
            "AUTHENTICATION_REQUIRED",
            "Bearer token required",
            401,
        )

    return credentials.credentials


def require_genie_principal(credentials: Credentials):
    token = raw_token(credentials)

    # Do not hold an authentication database session open for SSE.
    with get_session_factory()() as session:
        return authenticate_token(session, token, "api")


GeniePrincipal = Annotated[
    Principal,
    Depends(require_genie_principal),
]


def claim_turn(user_id, conversation_id, request):
    with get_session_factory().begin() as session:
        lock_user(session, user_id)

        owned_conversation(
            session,
            user_id,
            conversation_id,
        )

        expired = session.scalar(
            select(GenieTurn).where(
                GenieTurn.user_id == user_id,
                GenieTurn.status == "RUNNING",
                GenieTurn.lease_expires_at <= database_now(session),
            )
        )

        if expired is not None:
            recover_expired_turn(
                session,
                user_id,
                expired.conversation_id,
                expired.id,
            )

        return begin_turn(
            session,
            user_id,
            conversation_id,
            request,
        )


@router.get("/workspace", response_model=WorkspaceView)
def workspace(principal: GeniePrincipal, response: Response):
    with get_session_factory()() as session:
        result = read_workspace(session, principal.user_id)

    no_cache(response)
    return result


@router.post(
    "/conversations",
    response_model=ConversationView,
    status_code=201,
)
def new_conversation(
    principal: GeniePrincipal,
    response: Response,
):
    with get_session_factory().begin() as session:
        conversation = create_conversation(
            session,
            principal.user_id,
        )

        result = ConversationView.model_validate(conversation)

    no_cache(response)
    return result


@router.get(
    "/conversations",
    response_model=list[ConversationView],
)
def conversations(
    principal: GeniePrincipal,
    response: Response,
):
    with get_session_factory()() as session:
        result = [
            ConversationView.model_validate(item)
            for item in list_conversations(
                session,
                principal.user_id,
            )
        ]

    no_cache(response)
    return result


@router.get(
    "/conversations/{conversation_id}",
    response_model=ConversationHistory,
)
def conversation_history(
    conversation_id: UUID,
    principal: GeniePrincipal,
    response: Response,
):
    with get_session_factory()() as session:
        conversation = owned_conversation(
            session,
            principal.user_id,
            conversation_id,
        )

        turns = read_turns(
            session,
            principal.user_id,
            conversation_id,
        )

        result = ConversationHistory(
            conversation=ConversationView.model_validate(conversation),
            turns=[TurnView.model_validate(turn) for turn in turns],
        )

    no_cache(response)
    return result


@router.post(
    "/conversations/{conversation_id}/turns",
    response_model=TurnAccepted,
    status_code=202,
)
async def submit_turn(
    conversation_id: UUID,
    body: TurnRequest,
    request: Request,
    response: Response,
    principal: GeniePrincipal,
):
    registry = request.app.state.genie_tasks

    registry.reserve()
    started = False

    try:
        claim = await asyncio.to_thread(
            claim_turn,
            principal.user_id,
            conversation_id,
            body,
        )

        if claim.lease is not None:
            registry.start(claim.lease)
            started = True

        no_cache(response)

        return TurnAccepted(
            turn_id=claim.turn_id,
            status=claim.status,
            replayed=claim.replayed,
        )

    finally:
        if not started:
            registry.release()


@router.get(
    "/conversations/{conversation_id}/turns/{turn_id}",
    response_model=TurnView,
)
def turn_detail(
    conversation_id: UUID,
    turn_id: UUID,
    principal: GeniePrincipal,
    response: Response,
):
    with get_session_factory()() as session:
        turn = owned_turn(
            session,
            principal.user_id,
            conversation_id,
            turn_id,
        )

        result = TurnView.model_validate(turn)

    no_cache(response)
    return result


def read_event_batch(
    token,
    conversation_id,
    turn_id,
    after_sequence,
    *,
    allow_recovery=True,
):
    with get_session_factory()() as session:
        principal = authenticate_token(session, token, "api")

        turn = owned_turn(
            session,
            principal.user_id,
            conversation_id,
            turn_id,
        )

        expired = turn.status == "RUNNING" and turn.lease_expires_at <= database_now(session)

        status = turn.status

        events = [
            EventView.model_validate(event).model_dump(mode="json")
            for event in read_events(
                session,
                principal.user_id,
                conversation_id,
                turn_id,
                after_sequence=after_sequence,
            )
        ]

        user_id = principal.user_id

    if expired and allow_recovery:
        # Use a fresh transaction and the recovery service's locks.
        try:
            with get_session_factory().begin() as session:
                authenticate_token(session, token, "api")

                recover_expired_turn(
                    session,
                    user_id,
                    conversation_id,
                    turn_id,
                )

        except GenieError as exc:
            if exc.code != "TURN_STILL_RUNNING":
                raise

        return read_event_batch(
            token,
            conversation_id,
            turn_id,
            after_sequence,
            allow_recovery=False,
        )

    return status, events


def encode_event(event_type, payload, sequence=None):
    prefix = f"id: {sequence}\n" if sequence is not None else ""

    return (
        prefix
        + f"event: {event_type}\n"
        + "data: "
        + json.dumps(payload, ensure_ascii=False, allow_nan=False)
        + "\n\n"
    )


async def stream_turn_events(
    request,
    token,
    conversation_id,
    turn_id,
    cursor,
    initial,
):
    status, events = initial
    idle_polls = 0

    while not await request.is_disconnected():
        for event in events:
            cursor = event["sequence"]

            yield encode_event(
                event["event_type"],
                event,
                cursor,
            )

        if status != "RUNNING":
            return

        if events:
            idle_polls = 0
        else:
            idle_polls += 1

        if idle_polls >= 20:
            yield ": heartbeat\n\n"
            idle_polls = 0

        await asyncio.sleep(0.5)

        try:
            status, events = await asyncio.to_thread(
                read_event_batch,
                token,
                conversation_id,
                turn_id,
                cursor,
            )

        except (AuthError, GenieError) as exc:
            yield encode_event(
                "stream_error",
                {"code": exc.code},
            )
            return


@router.get(
    "/conversations/{conversation_id}/turns/{turn_id}/events",
)
async def turn_events(
    conversation_id: UUID,
    turn_id: UUID,
    request: Request,
    credentials: Credentials,
    after_sequence: Annotated[int, Query(ge=0)] = 0,
    last_event_id: Annotated[str | None, Header()] = None,
):
    token = raw_token(credentials)
    cursor = after_sequence

    if last_event_id is not None:
        try:
            previous = int(last_event_id)

            if previous < 0:
                raise ValueError("Negative cursor")

            cursor = max(cursor, previous)

        except ValueError:
            raise GenieError(
                "INVALID_EVENT_CURSOR",
                "Last-Event-ID must be a nonnegative integer",
            ) from None

    # Authentication and ownership are checked before HTTP 200.
    initial = await asyncio.to_thread(
        read_event_batch,
        token,
        conversation_id,
        turn_id,
        cursor,
    )

    return StreamingResponse(
        stream_turn_events(
            request,
            token,
            conversation_id,
            turn_id,
            cursor,
            initial,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
        },
    )


@router.post(
    "/conversations/{conversation_id}/turns/{turn_id}/recover",
)
def recover_turn(
    conversation_id: UUID,
    turn_id: UUID,
    principal: GeniePrincipal,
    response: Response,
):
    with get_session_factory().begin() as session:
        result = recover_expired_turn(
            session,
            principal.user_id,
            conversation_id,
            turn_id,
        )

    no_cache(response)
    return result


async def genie_error_handler(_request: Request, exc: GenieError):
    if exc.code.endswith("_NOT_FOUND"):
        status = 404
    elif exc.code == "GENIE_CAPACITY_REACHED":
        status = 503
    elif exc.code == "INVALID_EVENT_CURSOR":
        status = 400
    else:
        status = 409

    return JSONResponse(
        status_code=status,
        content={
            "detail": {
                "code": exc.code,
                "message": exc.message,
            }
        },
    )


def install_genie_routes(app: FastAPI):
    app.state.genie_tasks = TurnTaskRegistry()
    app.include_router(router)
    app.add_exception_handler(
        GenieError,
        genie_error_handler,
    )
