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


def chat_room(owner, *, expected=2, budget=1500, personal=300):
    created = owner.post(
        "/api/groups/chat",
        {
            "title": "Chat lunch",
            "budget": budget,
            "personal_budget": personal,
            "expected_members": expected,
        },
        201,
    )
    return created, f"/api/groups/{created['group']['id']}", created["invite"]["invite_token"]


def test_chat_lobby_separates_group_and_personal_budget_and_preserves_privacy(actors):
    owner, guest, outsider = actors
    created, base, invite = chat_room(owner)
    room = created["group"]
    assert room["workflow"] == "chat"
    assert room["chat_phase"] == "LOBBY" and room["expected_members"] == 2
    assert room["settings"]["budget"] == 1500
    assert room["delivery_address"] == owner.profile["address_line"]
    assert room["members"][0]["effective_allergens"] == ["peanut"]
    assert room["members"][0]["effective_budget"] == 300
    assert room["members"][0]["ready"]
    assert room["owner_budget"] == 500
    assert owner.get("/api/cart")["budget_paise"] == 50000

    guest_room = guest.post("/api/groups/join", {"invite_token": invite})
    own_record = next(m for m in guest_room["members"] if m["is_self"])
    assert own_record["effective_budget"] is None and not own_record["ready"]
    assert own_record["effective_diet"] == "jain"
    assert set(own_record["effective_allergens"]) == {"dairy", "egg"}
    assert guest_room["delivery_address"] is None
    assert guest_room["owner_budget"] is None
    assert next(m for m in guest_room["members"] if not m["is_self"])["preferences"] is None

    outsider.get(base, 404)
    outsider.post("/api/groups/join", {"invite_token": invite}, 409)
    guest.put(base + "/settings", {"budget": 2000}, 403)
    guest.put(base + "/me", {"ready": True, "diet": "nonveg"}, 409)
    guest.put(base + "/lobby/me", {"budget": 400, "ready": True, "allergens": []}, 422)
    guest.put(base + "/lobby/me", {"budget": 1501, "ready": True}, 422)
    guest.put(base + "/lobby/me", {"budget": 400, "ready": True})
    host = owner.get(base)
    member = next(m for m in host["members"] if m["email"] == guest.email)
    assert member["effective_budget"] == 400
    assert member["effective_diet"] == "jain"
    assert set(member["effective_allergens"]) == {"dairy", "egg"}
    # Room-specific declared cap never changes the customer's saved account budget.
    assert guest.get("/api/cart")["budget_paise"] == 25000


def test_chat_start_requires_owner_all_expected_ready_and_current_profiles(actors):
    owner, guest, outsider = actors
    _, base, invite = chat_room(owner, expected=3)
    owner.post(base + "/start", status=409)
    guest.post("/api/groups/join", {"invite_token": invite})
    guest.put(base + "/lobby/me", {"budget": 200, "ready": True})
    owner.post(base + "/start", status=409)
    outsider.post("/api/groups/join", {"invite_token": invite})
    guest.post(base + "/start", status=403)
    owner.post(base + "/start", status=409)
    outsider.put(base + "/lobby/me", {"budget": 300, "ready": True})
    guest.profile_change(allergens=["egg", "dairy", "soy"])
    owner.post(base + "/start", status=409)
    guest.put(base + "/lobby/me", {"budget": 200, "ready": True})

    started = owner.post(base + "/start")
    assert started["chat_phase"] == "CHAT" and started["chat_started_at"]
    assert started["invite_expires_at"] is None
    assert guest.get(base)["chat_phase"] == "CHAT"
    assert all(member["ready"] for member in started["members"])
    owner.post(base + "/start", status=409)
    outsider.post("/api/groups/join", {"invite_token": invite}, 404)
    owner.post(base + "/invite", status=409)
    owner.delete(base + f"/members/{guest.id}", 409)
    guest.put(base + "/lobby/me", {"budget": 100, "ready": True}, 409)
    # The manual workflow cannot stage a cart from budget readiness alone.
    assert owner.post(base + "/plan", status=409)["detail"]["code"] == "GROUP_CHAT_WORKFLOW_REQUIRED"
    assert owner.get("/api/cart")["items"] == [] and guest.get("/api/cart")["items"] == []

    guest.delete(base + "/me", 204)
    lobby = owner.get(base)
    assert lobby["chat_phase"] == "LOBBY"
    assert len(lobby["members"]) == 2 and not any(m["ready"] for m in lobby["members"])
    guest.get(base, 404)


def test_chat_room_settings_edits_reset_readiness_and_allow_owner_reopen(actors):
    owner, guest, _ = actors
    _, base, invite = chat_room(owner)
    guest.post("/api/groups/join", {"invite_token": invite})
    guest.put(base + "/lobby/me", {"budget": 200, "ready": True})
    settings = {"title": "Updated lunch", "budget": 1200, "personal_budget": 350, "expected_members": 2}
    guest.put(base + "/lobby/settings", settings, 403)
    room = owner.put(base + "/lobby/settings", settings)
    assert room["settings"]["budget"] == 1200
    assert room["title"] == "Updated lunch"
    assert not next(m for m in room["members"] if m["role"] == "member")["ready"]
    owner.post(base + "/start", status=409)
    guest.put(base + "/lobby/me", {"budget": 200, "ready": True})
    owner.post(base + "/start")
    guest.post(base + "/reopen", status=403)
    room = owner.post(base + "/reopen")
    assert room["chat_phase"] == "LOBBY" and room["chat_started_at"] is None
    assert not any(m["ready"] for m in room["members"])
    assert owner.get("/api/cart")["budget_paise"] == 50000


def test_invalid_chat_creation_rejected(actors):
    owner, _, _ = actors
    for payload in [
        {"personal_budget": 300, "expected_members": 2},
        {"budget": 1000, "personal_budget": 1001, "expected_members": 2},
        {"budget": 1000, "personal_budget": 300, "expected_members": 1},
        {"budget": 1000, "personal_budget": 300, "expected_members": 21},
        {"budget": 1000, "personal_budget": 300, "expected_members": 2, "address_line": "spoofed"},
    ]:
        owner.post("/api/groups/chat", payload, 422)


def open_shared_chat(owner, guest, *, group_budget=1500, owner_budget=300, guest_budget=400):
    _, base, invite = chat_room(owner, budget=group_budget, personal=owner_budget)
    guest.post("/api/groups/join", {"invite_token": invite})
    guest.put(base + "/lobby/me", {"budget": guest_budget, "ready": True})
    owner.post(base + "/start")
    return base + "/chat"


def ask_group(customer, path, text="suggest Jain Bowl", quantity=1):
    chat = customer.get(path)
    return customer.post(path + "/messages", {
        "started_at": chat["started_at"], "request_id": str(uuid4()),
        "text": text, "ask_genie": True, "quantity": quantity,
    })


def choose_group(customer, path, dish, quantity=1, status=200):
    return customer.put(path + "/choices", {
        "expected_version": customer.get(path)["version"],
        "items": [{"dish_id": dish["id"], "quantity": quantity,
                   "expected_unit_price_paise": dish["price_paise"]}],
    }, status)


def confirm_choices(customer, path):
    return customer.put(path + "/ready", {
        "expected_version": customer.get(path)["version"], "ready": True,
    })


def stage_body(owner, path, *, approve=False):
    chat = owner.get(path)
    return {"expected_version": chat["version"],
            "expected_cart_version": owner.get("/api/cart")["version"],
            "expected_total_paise": chat["total_paise"],
            "authorize_group_budget": approve}


def test_shared_chat_messages_and_isolated_selection(actors):
    owner, guest, outsider = actors
    path = open_shared_chat(owner, guest)
    outsider.get(path, 404)
    chat = owner.get(path)
    payload = {"started_at": chat["started_at"], "request_id": str(uuid4()), "text": "Lunch?"}
    guest.post(path + "/messages", {**payload, "sender_id": owner.id}, 422)
    guest.post(path + "/messages", payload)
    guest.post(path + "/messages", payload)  # idempotent retry
    seen = owner.get(path)
    assert len(seen["messages"]) == 1 and seen["messages"][0]["sender_id"] == guest.id
    assert next(p for p in guest.get(path)["people"] if p["user_id"] == owner.id)["budget_paise"] is None
    response = ask_group(guest, path)
    options = response["messages"][-1]["options"]
    assert [o["dish"]["name"] for o in options] == ["Jain Bowl"]
    dish = options[0]["dish"]
    assert owner.get(path)["messages"][-1]["options"] == options
    choose_group(guest, path, dish, quantity=3)
    choose_group(guest, path, dish, quantity=4, status=422)
    assert guest.get(path)["total_paise"] == 37500
    forged = {"expected_version": guest.get(path)["version"], "items": [], "user_id": owner.id}
    guest.put(path + "/choices", forged, 422)
    assert owner.get("/api/cart")["items"] == guest.get("/api/cart")["items"] == []
    choose_group(owner, path, dish, quantity=2)
    confirm_choices(owner, path)
    confirm_choices(guest, path)
    assert owner.get(path)["all_confirmed"]
    # Only the organizer may stage, even with the exact public bill.
    guest.post(path + "/stage", stage_body(guest, path, approve=True), 403)
    owner.post(path + "/stage", stage_body(owner, path), 422)
    staged = owner.post(path + "/stage", stage_body(owner, path, approve=True))
    assert staged["cart"]["total_paise"] == 62500
    assert staged["cart"]["items"][0]["quantity"] == 5
    assert sorted(a["share_paise"] for a in staged["allocations"]) == [25000, 37500]
    assert guest.get("/api/cart")["items"] == []
    assert guest.get(path)["status"] == "STAGED"
    guest.put(path + "/choices", {"expected_version": guest.get(path)["version"], "items": []}, 409)
    preview = owner.post("/api/orders/preview")
    assert preview["delivery_address"] == owner.profile["address_line"]
    body = {"confirmation_id": preview["confirmation_id"]}
    guest.post("/api/orders/place", body, 422)
    placed = owner.post("/api/orders/place", body)
    assert placed["total_paise"] == 62500
    assert guest.get(path)["placed_at"] is not None
    assert owner.get("/api/auth/me")["profile"]["budget"] == 500


def test_shared_chat_group_cap_allergens_stale_version_and_profile(actors):
    owner, guest, _ = actors
    path = open_shared_chat(owner, guest, group_budget=400, owner_budget=300, guest_budget=300)
    dish = ask_group(guest, path)["messages"][-1]["options"][0]["dish"]
    with get_session_factory().begin() as db:
        unsafe = db.scalar(select(Dish).where(Dish.restaurant_id == dish["restaurant_id"], Dish.name == "Peanut Bowl"))
        bad = {"id": unsafe.id, "price_paise": unsafe.price_paise}
    choose_group(guest, path, bad, status=422)
    old = owner.get(path)["version"]
    choose_group(guest, path, dish, quantity=2)
    owner.put(path + "/choices", {"expected_version": old, "items": []}, 409)
    choose_group(owner, path, dish, quantity=2, status=422)
    choose_group(owner, path, dish)
    confirm_choices(owner, path)
    confirm_choices(guest, path)
    choose_group(guest, path, dish, quantity=1)
    assert not owner.get(path)["all_confirmed"]
    owner.post(path + "/stage", stage_body(owner, path), 409)
    guest.profile_change(allergens=["dairy", "egg", "soy"])
    assert not owner.get(path)["profiles_current"]
    choose_group(owner, path, dish, status=409)
    owner.post(path.rsplit("/", 1)[0] + "/reopen")
    owner.get(path, 409)


def test_shared_chat_high_value_and_post_stage_profile_recheck(actors):
    owner, guest, _ = actors
    path = open_shared_chat(owner, guest, group_budget=3000, owner_budget=1500, guest_budget=1500)
    dish = ask_group(owner, path)["messages"][-1]["options"][0]["dish"]
    choose_group(owner, path, dish, quantity=10)
    choose_group(guest, path, dish, quantity=10)
    confirm_choices(owner, path)
    confirm_choices(guest, path)
    staged = owner.post(path + "/stage", stage_body(owner, path, approve=True))
    assert staged["cart"]["total_paise"] == 250000
    preview = owner.post("/api/orders/preview")
    body = {"confirmation_id": preview["confirmation_id"]}
    assert preview["requires_additional_approval"]
    assert owner.post("/api/orders/place", body, 422)["detail"]["code"] == "HIGH_VALUE_APPROVAL_REQUIRED"
    guest.post("/api/orders/approve-high-value", body, 422)
    owner.post("/api/orders/approve-high-value", body)
    guest.profile_change(allergens=["dairy", "egg", "soy"])
    assert owner.post("/api/orders/place", body, 422)["detail"]["code"] == "STALE_GROUP_CHECKOUT"
    assert owner.get("/api/cart")["total_paise"] == 250000
    assert guest.get(path)["placed_at"] is None


def test_shared_chat_multiple_items_price_change_and_exact_checkout(actors):
    owner, guest, _ = actors
    path = open_shared_chat(owner, guest)
    first = ask_group(owner, path)["messages"][-1]["options"][0]["dish"]
    second_id = first["id"][:-1] + "H"
    with get_session_factory().begin() as db:
        db.add(Dish(id=second_id, restaurant_id=first["restaurant_id"], name="Jain Rice",
                    veg_type="veg", jain_friendly=True, spice_level=1, price_paise=8000,
                    prep_minutes=10, rating=4.5))
    second = ask_group(owner, path, "Jain Rice")["messages"][-1]["options"][0]["dish"]
    owner.put(path + "/choices", {"expected_version": owner.get(path)["version"], "items": [
        {"dish_id": first["id"], "quantity": 1, "expected_unit_price_paise": 12500},
        {"dish_id": second["id"], "quantity": 2, "expected_unit_price_paise": 8000},
    ]})
    choose_group(guest, path, second, quantity=1)
    confirm_choices(owner, path)
    confirm_choices(guest, path)
    staged = owner.post(path + "/stage", stage_body(owner, path))
    assert staged["cart"]["total_paise"] == 36500
    assert len(staged["allocations"]) == 3
    assert len(staged["cart"]["items"]) == 2
    # A small catalogue price change could otherwise fit the group cart budget
    # while violating a participant's exact confirmed share.
    with get_session_factory().begin() as db:
        db.get(Dish, second_id).price_paise = 8100
    assert owner.post("/api/orders/preview", status=422)["detail"]["code"] == "STALE_GROUP_CHECKOUT"
    with get_session_factory().begin() as db:
        db.get(Dish, second_id).price_paise = 8000
    preview = owner.post("/api/orders/preview")
    assert owner.post("/api/orders/place", {"confirmation_id": preview["confirmation_id"]})["total_paise"] == 36500


def test_shared_chat_high_value_success_after_separate_owner_approval(actors):
    owner, guest, _ = actors
    path = open_shared_chat(owner, guest, group_budget=3000, owner_budget=1500, guest_budget=1500)
    dish = ask_group(owner, path)["messages"][-1]["options"][0]["dish"]
    for customer in (owner, guest):
        choose_group(customer, path, dish, quantity=10)
        confirm_choices(customer, path)
    owner.post(path + "/stage", stage_body(owner, path, approve=True))
    preview = owner.post("/api/orders/preview")
    body = {"confirmation_id": preview["confirmation_id"]}
    owner.post("/api/orders/place", body, 422)
    owner.post("/api/orders/approve-high-value", body)
    assert owner.post("/api/orders/place", body)["total_paise"] == 250000
    assert guest.get(path)["placed_at"] is not None
