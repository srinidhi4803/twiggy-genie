"""Real database/API tests; no model calls and all users/orders are test fixtures."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.catalogue.ingestion import CatalogueSource, seed_catalogue
from backend.db import get_session_factory
from backend.genie.privacy import redact_payload
from backend.main import create_app
from backend.models import Dish, GroupRoom, Order, Restaurant, User, UserProfile


@pytest.fixture
def client():
    with TestClient(create_app(), base_url="http://127.0.0.1:8000") as test_client:
        yield test_client


@pytest.fixture
def city():
    suffix = uuid4().hex[:9]
    name = f"Collaborative Test {suffix}"
    restaurant_id = f"R{suffix}"

    def dish(code, title, price, *, allergens=None, diet="veg", jain=True):
        return {
            "id": f"D{suffix}{code}",
            "restaurant_id": restaurant_id,
            "name": title,
            "price": price,
            "veg_type": diet,
            "jain_friendly": jain,
            "allergens": allergens or [],
            "spice_level": 3,
            "prep_minutes": 10,
            "rating": 4.5,
        }

    with get_session_factory().begin() as session:
        seed_catalogue(
            session,
            CatalogueSource.model_validate(
                {
                    "restaurants": [
                        {
                            "id": restaurant_id,
                            "name": "Collaborative Test Kitchen",
                            "city": name,
                            "cuisine": "Indian",
                            "description": "Test catalogue",
                            "lat": 17.4,
                            "lng": 78.4,
                            "rating": 4.5,
                            "open_hours": "10:00-23:00",
                            "is_open": True,
                            "price_band": 1,
                        }
                    ],
                    "dishes": [
                        dish("A", "Jain Bowl", 125),
                        dish("B", "Dairy Bowl", 60, allergens=["dairy"]),
                        dish("C", "Peanut Bowl", 80, allergens=["peanut"]),
                        dish("D", "Egg Bowl", 40, allergens=["egg"], diet="egg", jain=False),
                        dish("E", "Vegetable Bowl", 50, jain=False),
                        dish("F", "Chicken Bowl", 30, diet="nonveg", jain=False),
                        dish("G", "Soy Dairy Bowl", 65, allergens=["soy", "dairy"]),
                    ],
                }
            ),
        )
    try:
        yield name
    finally:
        with get_session_factory().begin() as session:
            users = select(UserProfile.user_id).where(UserProfile.city == name)
            session.execute(delete(Order).where(Order.user_id.in_(users)))
            session.execute(delete(User).where(User.id.in_(users)))
            session.execute(delete(Dish).where(Dish.restaurant_id == restaurant_id))
            session.execute(delete(Restaurant).where(Restaurant.id == restaurant_id))


def checked(response, status=200):
    assert response.status_code == status, response.text
    return response.json() if status != 204 else None


class Customer:
    def __init__(self, client, city, label, diet, allergens, budget):
        self.client = client
        self.profile = {
            "city": city,
            "diet": diet,
            "allergens": allergens,
            "budget": budget,
            "address_line": f"{label} test address",
            "latitude": 17.4,
            "longitude": 78.4,
        }
        self.email = f"{label}-{uuid4().hex}@example.com"
        signed = checked(
            client.post(
                "/api/auth/signup",
                json={
                    "email": self.email,
                    "password": "FixturePassword1234!",
                    "profile": self.profile,
                },
            ),
            201,
        )
        self.headers = {"Authorization": f"Bearer {signed['token']}"}
        self.id = self.get("/api/auth/me")["user_id"]

    def get(self, path, status=200):
        return checked(self.client.get(path, headers=self.headers), status)

    def post(self, path, body=None, status=200):
        return checked(self.client.post(path, headers=self.headers, json=body), status)

    def put(self, path, body, status=200):
        return checked(self.client.put(path, headers=self.headers, json=body), status)

    def delete(self, path, status=200):
        return checked(self.client.delete(path, headers=self.headers), status)

    def profile_change(self, **values):
        self.profile.update(values)
        return self.put("/api/auth/profile", self.profile)


@pytest.fixture
def actors(client, city):
    return (
        Customer(client, city, "organizer", "nonveg", ["peanut"], 500),
        Customer(client, city, "guest", "jain", ["dairy", "egg"], 250),
        Customer(client, city, "outsider", "nonveg", [], 500),
    )


def make_room(owner, guest, **settings):
    created = owner.post(
        "/api/groups",
        {
            "title": "Dinner together",
            "budget": 500,
            "split_mode": "equal",
            **settings,
        },
        201,
    )
    group_id = created["group"]["id"]
    token = created["invite"]["invite_token"]
    base = f"/api/groups/{group_id}"
    guest.post("/api/groups/join", {"invite_token": token})
    return base, token


def ready(owner, guest, base, quantity=1):
    owner.put(base + "/me", {"ready": True, "quantity": quantity, "diet": "nonveg"})
    return guest.put(base + "/me", {"ready": True, "quantity": quantity, "diet": "nonveg"})


def test_authenticated_invitation_privacy_idempotence_and_owner_authority(actors):
    owner, guest, outsider = actors
    base, token = make_room(owner, guest)
    assert len(guest.post("/api/groups/join", {"invite_token": token})["members"]) == 2

    host_view = owner.get(base)
    assert {m["email"] for m in host_view["members"]} == {owner.email, guest.email}
    assert host_view["delivery_address"] == owner.profile["address_line"]

    guest_view = guest.get(base)
    assert guest_view["delivery_address"] is None
    assert guest_view["owner_budget"] is None
    assert guest_view["invite_expires_at"] is None
    host_record = next(m for m in guest_view["members"] if m["role"] == "owner")
    assert host_record["email"] is None and host_record["preferences"] is None
    assert outsider.get(base, 404)["detail"]["code"] == "GROUP_NOT_FOUND"
    assert guest.post(base + "/invite", status=403)["detail"]["code"] == "GROUP_OWNER_REQUIRED"
    assert guest.post(base + "/plan", status=403)["detail"]["code"] == "GROUP_OWNER_REQUIRED"
    guest.put(base + "/settings", {"budget": 1000}, status=403)
    guest.put(base + "/me", {"ready": True, "user_id": owner.id}, status=422)
    assert owner.get("/api/groups")[0]["role"] == "owner"
    assert guest.get("/api/groups")[0]["role"] == "member"
    assert guest.post(base + "/apply", {"group_plan_token": token}, 403)
    assert guest.get("/api/cart")["items"] == []


def test_invite_rotation_revocation_removal_and_expiry(actors):
    owner, guest, outsider = actors
    base, token = make_room(owner, guest)
    changed = owner.post(base + "/invite")
    replacement = changed["invite_token"]
    outsider.post("/api/groups/join", {"invite_token": token}, 404)
    owner.delete(base + f"/members/{guest.id}")
    guest.post("/api/groups/join", {"invite_token": replacement}, 404)
    assert guest.get("/api/groups") == []
    grant = owner.post(base + "/invite")
    owner.delete(base + "/invite")
    outsider.post("/api/groups/join", {"invite_token": grant["invite_token"]}, 404)
    expiring = owner.post(base + "/invite")
    with get_session_factory().begin() as session:
        room = session.get(GroupRoom, UUID(expiring["group_id"]))
        room.invite_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    outsider.post("/api/groups/join", {"invite_token": expiring["invite_token"]}, 404)
    assert len(owner.get(base)["members"]) == 1
    owner.post(base + "/close")
    assert owner.get("/api/groups") == []


def test_combined_profile_guardrails_exact_bill_and_organizer_checkout(actors):
    owner, guest, outsider = actors
    base, token = make_room(owner, guest)
    owner.post(base + "/plan", status=409)
    ready(owner, guest, base)
    guest.put(base + "/me", {"ready": True, "allergens": ["DAIRY", "PEENUT"], "diet": "NON-VEG"})

    host = owner.get(base)
    member = next(m for m in host["members"] if m["email"] == guest.email)
    assert member["effective_diet"] == "jain"
    assert set(member["effective_allergens"]) == {"dairy", "egg", "peanut"}

    plan = owner.post(base + "/plan")
    assert plan["status"] == "READY"
    assert plan["total_paise"] == 25000
    assert sum(row["share_paise"] for row in plan["allocations"]) == 25000
    for row in plan["allocations"]:
        assert row["dish"]["name"] == "Jain Bowl"
        assert row["dish"]["jain_friendly"]
        assert not set(row["dish"]["allergens"]) & {"dairy", "egg", "peanut"}
    assert owner.get("/api/cart")["items"] == []
    args = {"group_plan_token": plan["group_plan_token"]}
    guest.post(base + "/apply", args, 403)
    outsider.post(base + "/apply", args, 404)
    # Collaborative capability cannot bypass group checks via the RC9A API.
    owner.post("/api/cart/group/apply", args, 422)
    staged = owner.post(base + "/apply", args)
    assert staged["cart"]["total_paise"] == 25000
    assert staged["cart"]["items"][0]["quantity"] == 2
    assert guest.get("/api/cart")["items"] == []
    assert owner.get(base)["status"] == "STAGED"
    assert guest.get(base)["staged_result"] is None
    guest.post("/api/groups/join", {"invite_token": token}, 404)
    owner.post(base + "/apply", args, 409)
    guest.put(base + "/me", {"ready": True, "quantity": 99}, 409)

    # Existing checkout, not group staging, is the sole order-placement path.
    preview = owner.post("/api/orders/preview")
    assert preview["delivery_address"] == owner.profile["address_line"]
    assert preview["cart"]["total_paise"] == staged["cart"]["total_paise"]
    confirmation = {"confirmation_id": preview["confirmation_id"]}
    guest.post("/api/orders/place", confirmation, 422)
    order = owner.post("/api/orders/place", confirmation)
    assert order["delivery_address"] == owner.profile["address_line"]
    assert order["total_paise"] == 25000
    assert owner.get("/api/cart")["items"] == []


def test_stale_plans_after_member_settings_and_profile_changes(actors):
    owner, guest, _ = actors
    base, _ = make_room(owner, guest)
    ready(owner, guest, base)
    first = owner.post(base + "/plan")["group_plan_token"]
    guest.put(base + "/me", {"ready": True, "quantity": 2})
    owner.post(base + "/apply", {"group_plan_token": first}, 409)
    second = owner.post(base + "/plan")["group_plan_token"]
    owner.put(base + "/settings", {"budget": 500, "split_mode": "by_item"})
    owner.post(base + "/apply", {"group_plan_token": second}, 409)
    third = owner.post(base + "/plan")["group_plan_token"]
    guest.profile_change(allergens=["dairy", "egg", "soy"])
    owner.post(base + "/apply", {"group_plan_token": third}, 409)
    assert not next(m for m in owner.get(base)["members"] if m["email"] == guest.email)["ready"]
    owner.post(base + "/plan", status=409)
    assert owner.get("/api/cart")["items"] == []


def test_member_budget_and_unavailable_plan_do_not_change_cart(actors):
    owner, guest, _ = actors
    base, _ = make_room(owner, guest, budget=100)
    ready(owner, guest, base)
    blocked = owner.post(base + "/plan")
    assert blocked["status"] == "NO_FEASIBLE_PLAN"
    assert blocked["group_plan_token"] is None
    owner.put(base + "/settings", {"budget": 500})
    guest.put(base + "/me", {"ready": True, "budget": 100})
    blocked = owner.post(base + "/plan")
    assert blocked["status"] == "NO_FEASIBLE_PLAN"
    assert owner.get("/api/cart")["items"] == []


def test_over_2000_uses_existing_separate_high_value_approval(actors):
    owner, guest, _ = actors
    owner.profile_change(budget=4000)
    guest.profile_change(budget=2000)
    base, _ = make_room(owner, guest, budget=4000)
    ready(owner, guest, base, quantity=12)
    plan = owner.post(base + "/plan")
    assert plan["status"] == "READY" and plan["total_paise"] == 300000
    assert plan["requires_additional_approval"]
    owner.post(base + "/apply", {"group_plan_token": plan["group_plan_token"]})
    preview = owner.post("/api/orders/preview")
    assert preview["requires_additional_approval"]
    confirmation = {"confirmation_id": preview["confirmation_id"]}
    blocked = owner.post("/api/orders/place", confirmation, 422)
    assert blocked["detail"]["code"] == "HIGH_VALUE_APPROVAL_REQUIRED"
    assert owner.post("/api/orders/approve-high-value", confirmation)["approved"]
    assert owner.post("/api/orders/place", confirmation)["total_paise"] == 300000


def test_member_leave_invalidates_plan(actors):
    owner, guest, outsider = actors
    base, token = make_room(owner, guest)
    ready(owner, guest, base)
    previous = owner.post(base + "/plan")["group_plan_token"]
    guest.delete(base + "/me", 204)
    assert guest.get(base, 404)
    outsider.post("/api/groups/join", {"invite_token": token})
    owner.post(base + "/apply", {"group_plan_token": previous}, 409)
    owner.post(base + "/plan", status=409)
    assert owner.get("/api/cart")["items"] == []


def test_requested_group_budget_cannot_authorize_extra_spending(actors):
    owner, guest, _ = actors
    base, _ = make_room(owner, guest, budget=1000, split_mode="by_item")
    owner.put(base + "/me", {"ready": True, "quantity": 3})
    guest.put(base + "/me", {"ready": True, "quantity": 2})
    plan = owner.post(base + "/plan")
    assert plan["status"] == "BUDGET_APPROVAL_REQUIRED"
    assert plan["minimum_required_paise"] == 62500
    assert plan["effective_budget_paise"] == 50000
    assert plan["group_plan_token"] is None
    assert owner.get("/api/cart")["items"] == []


def test_confirmation_expiry_and_existing_cart_preserve_atomicity(actors):
    owner, guest, _ = actors
    base, _ = make_room(owner, guest)
    ready(owner, guest, base)
    first = owner.post(base + "/plan")
    with get_session_factory().begin() as session:
        room = session.get(GroupRoom, UUID(base.rsplit("/", 1)[1]))
        room.plan_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    owner.post(base + "/apply", {"group_plan_token": first["group_plan_token"]}, 409)
    second = owner.post(base + "/plan")
    dish_id = second["allocations"][0]["dish"]["id"]
    owner.post("/api/cart/items", {"dish_id": dish_id, "quantity": 1})
    owner.post(base + "/apply", {"group_plan_token": second["group_plan_token"]}, 422)
    assert owner.get("/api/cart")["items"][0]["quantity"] == 1
    assert owner.post(base + "/plan")["status"] == "CART_NOT_EMPTY"


def test_invite_and_inner_capabilities_are_redacted():
    assert redact_payload(
        {
            "invite_token": "invite",
            "inner_token": "inner",
            "group_plan_token": "plan",
            "invite_digest": "digest",
            "plan_digest": "digest",
            "total": 250,
        }
    ) == {
        "invite_token": "[REDACTED]",
        "inner_token": "[REDACTED]",
        "group_plan_token": "[REDACTED]",
        "invite_digest": "[REDACTED]",
        "plan_digest": "[REDACTED]",
        "total": 250,
    }
