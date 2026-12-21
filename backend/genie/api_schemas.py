from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ConversationView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class TurnView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    conversation_id: UUID
    client_request_id: UUID
    turn_number: int
    action: str
    user_message: str | None
    assistant_message: str | None
    target_checkout_id: UUID | None
    status: str
    model_provider: str | None
    model_name: str | None
    input_tokens: int | None
    output_tokens: int | None
    cost_microusd: int | None
    created_at: datetime
    finished_at: datetime | None


class ConversationHistory(BaseModel):
    conversation: ConversationView
    turns: list[TurnView]


class TurnAccepted(BaseModel):
    turn_id: UUID
    status: str
    replayed: bool


class EventView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sequence: int
    event_type: str
    payload: dict
    occurred_at: datetime
