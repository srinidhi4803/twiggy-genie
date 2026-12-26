"""API-audience only. Neither invite nor collaborative plan tokens are MCP tools."""

from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Response

from backend.auth.router import Authenticated, Database, no_cache
from backend.collaborative_groups import chat, service
from backend.collaborative_groups.chat_schemas import ChatChoose, ChatSend, ChatStage, ChatView, ChoiceReady
from backend.collaborative_groups.schemas import (
    ChatLobbyUpdate,
    ChatRoomCreate,
    InviteGrant,
    JoinRequest,
    MemberUpdate,
    RoomCreated,
    RoomPlanApply,
    RoomSettings,
    RoomSummary,
    RoomView,
)
from backend.group_orders.schemas import GroupApplyResult, GroupPlan

router = APIRouter(
    prefix="/api/groups", tags=["Collaborative groups"], dependencies=[Depends(no_cache)]
)


@router.get("", response_model=list[RoomSummary])
def list_groups(principal: Authenticated, session: Database):
    return service.list_rooms(session, principal.user_id)


@router.post("", response_model=RoomCreated, status_code=201)
def create_group(request: RoomSettings, principal: Authenticated, session: Database):
    result = service.create_room(session, principal.user_id, request)
    session.commit()
    return result


@router.post("/chat", response_model=RoomCreated, status_code=201)
def create_chat_group(request: ChatRoomCreate, principal: Authenticated, session: Database):
    result = service.create_chat_room(session, principal.user_id, request)
    session.commit()
    return result


@router.put("/{group_id}/lobby/settings", response_model=RoomView)
def chat_settings(group_id: UUID, request: ChatRoomCreate, principal: Authenticated, session: Database):
    result = service.update_chat_settings(session, principal.user_id, group_id, request)
    session.commit()
    return result


@router.put("/{group_id}/lobby/me", response_model=RoomView)
def chat_lobby(group_id: UUID, request: ChatLobbyUpdate, principal: Authenticated, session: Database):
    result = service.update_chat_lobby(session, principal.user_id, group_id, request)
    session.commit()
    return result


@router.post("/{group_id}/start", response_model=RoomView)
def start_chat(group_id: UUID, principal: Authenticated, session: Database):
    result = service.start_chat(session, principal.user_id, group_id)
    session.commit()
    return result


@router.post("/{group_id}/reopen", response_model=RoomView)
def reopen_chat(group_id: UUID, principal: Authenticated, session: Database):
    result = service.reopen_chat_lobby(session, principal.user_id, group_id)
    session.commit()
    return result


@router.get("/{group_id}/chat", response_model=ChatView)
def get_chat(group_id: UUID, principal: Authenticated, session: Database):
    return chat.get(session, principal.user_id, group_id)


@router.post("/{group_id}/chat/messages", response_model=ChatView)
def send_chat(group_id: UUID, request: ChatSend, principal: Authenticated, session: Database):
    result = chat.send(session, principal.user_id, group_id, request)
    session.commit()
    return result


@router.put("/{group_id}/chat/choices", response_model=ChatView)
def choose_chat(group_id: UUID, request: ChatChoose, principal: Authenticated, session: Database):
    result = chat.choose(session, principal.user_id, group_id, request)
    session.commit()
    return result


@router.put("/{group_id}/chat/ready", response_model=ChatView)
def ready_chat(group_id: UUID, request: ChoiceReady, principal: Authenticated, session: Database):
    result = chat.ready(session, principal.user_id, group_id, request)
    session.commit()
    return result


@router.post("/{group_id}/chat/stage", response_model=GroupApplyResult)
def stage_chat(group_id: UUID, request: ChatStage, principal: Authenticated, session: Database):
    result = chat.stage(session, principal.user_id, group_id, request)
    session.commit()
    return result


@router.post("/join", response_model=RoomView)
def join_group(request: JoinRequest, principal: Authenticated, session: Database):
    result = service.join_room(session, principal.user_id, request.invite_token)
    session.commit()
    return result


@router.get("/{group_id}", response_model=RoomView)
def get_group(group_id: UUID, principal: Authenticated, session: Database):
    return service.get_room(session, principal.user_id, group_id)


@router.put("/{group_id}/settings", response_model=RoomView)
def settings(group_id: UUID, request: RoomSettings, principal: Authenticated, session: Database):
    result = service.update_settings(session, principal.user_id, group_id, request)
    session.commit()
    return result


@router.put("/{group_id}/me", response_model=RoomView)
def preferences(group_id: UUID, request: MemberUpdate, principal: Authenticated, session: Database):
    result = service.update_member(session, principal.user_id, group_id, request)
    session.commit()
    return result


@router.delete("/{group_id}/me", status_code=204, response_class=Response)
def leave_group(group_id: UUID, principal: Authenticated, session: Database):
    service.leave_room(session, principal.user_id, group_id)
    session.commit()
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.delete("/{group_id}/members/{member_id}", response_model=RoomView)
def remove_member(group_id: UUID, member_id: UUID, principal: Authenticated, session: Database):
    result = service.remove_member(session, principal.user_id, group_id, member_id)
    session.commit()
    return result


@router.post("/{group_id}/invite", response_model=InviteGrant)
def rotate_invite(group_id: UUID, principal: Authenticated, session: Database):
    result = service.rotate_invite(session, principal.user_id, group_id)
    session.commit()
    return result


@router.delete("/{group_id}/invite", response_model=RoomView)
def revoke_invite(group_id: UUID, principal: Authenticated, session: Database):
    result = service.revoke_invite(session, principal.user_id, group_id)
    session.commit()
    return result


@router.post("/{group_id}/plan", response_model=GroupPlan)
def plan(group_id: UUID, principal: Authenticated, session: Database):
    result = service.plan_room(session, principal.user_id, group_id)
    session.commit()
    return result


@router.post("/{group_id}/apply", response_model=GroupApplyResult)
def apply(group_id: UUID, request: RoomPlanApply, principal: Authenticated, session: Database):
    result = service.apply_room(session, principal.user_id, group_id, request.group_plan_token)
    session.commit()
    return result


@router.post("/{group_id}/close", response_model=RoomView)
def close(group_id: UUID, principal: Authenticated, session: Database):
    result = service.close_room(session, principal.user_id, group_id)
    session.commit()
    return result


def install_group_routes(app: FastAPI):
    app.include_router(router)
