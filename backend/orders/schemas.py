from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend.cart.schemas import CartView


class ConfirmationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation_id: str = Field(
        min_length=43,
        max_length=43,
        pattern=r"^[A-Za-z0-9_-]+$",
    )


class PreviewOrderResponse(BaseModel):
    confirmation_id: str
    expires_at: datetime
    cart: CartView
    city: str
    delivery_address: str
    requires_additional_approval: bool


class ApprovalResponse(BaseModel):
    approved: bool
    expires_at: datetime


class OrderItemView(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price_paise: int
    line_total_paise: int
    veg_type: str
    jain_friendly: bool
    allergens: list[str]


class OrderEventView(BaseModel):
    status: str
    occurred_at: datetime


class OrderView(BaseModel):
    order_id: UUID
    restaurant_id: str
    restaurant_name: str
    status: str
    total_paise: int
    total_rupees: float
    eta_minutes: int
    city: str
    delivery_address: str
    created_at: datetime
    items: list[OrderItemView]
    timeline: list[OrderEventView]
    replayed: bool = False
