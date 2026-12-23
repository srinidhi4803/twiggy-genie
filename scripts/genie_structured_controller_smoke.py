import json
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx2
from mcp import Client
from mcp.client.oauth import BearerAuth
from sqlalchemy import func, select

from backend.auth.security import authenticate_token
from backend.cart.service import view_cart
from backend.db import get_session_factory
from backend.genie.controller import run_turn
from backend.genie.providers.base import ModelReply, ModelToolCall
from backend.genie.schemas import ConversationContext, TurnRequest, UsageMetrics
from backend.genie.state import begin_turn, create_conversation, read_events
from backend.models import Dish, GenieConversation, GenieTurn, Order
from scripts.mcp_live_smoke import (
    call,
    cleanup_test_users,
    issue_test_token,
    run_live_verification,
)


@asynccontextmanager
async def forbidden_model(**kwargs):
    raise AssertionError("Unexpected LLM invocation")
    yield


class ScriptedModel:
    def __init__(self, proposal, structured_json):
        self.proposal = proposal
        self.structured_json = structured_json

    async def next_reply(self):
        if self.structured_json:
            return ModelReply(text=json.dumps(self.proposal))

        return ModelReply(
            calls=(
                ModelToolCall(
                    id="interpretation-1",
                    name="submit_intent",
                    arguments=self.proposal,
                ),
            ),
        )

    def usage(self):
        return UsageMetrics(
            model_provider="scripted",
            model_name="integration-test",
            input_tokens=100,
            output_tokens=50,
        )


async def verify_controller(base_url):
    tokens = []
    model_calls = []

    try:
        async with httpx2.AsyncClient(base_url=base_url, timeout=15) as http:
            token = await issue_test_token(http, tokens, 600)

        with get_session_factory().begin() as session:
            user = authenticate_token(session, token, "mcp")
            user_id = user.user_id
            conversation_id = create_conversation(session, user_id).id

        endpoint = f"{base_url}/mcp"

        async def submit(message, factory=forbidden_model):
            with get_session_factory().begin() as session:
                lease = begin_turn(
                    session,
                    user_id,
                    conversation_id,
                    TurnRequest(
                        client_request_id=uuid4(),
                        message=message,
                    ),
                ).lease

            result = await run_turn(
                lease,
                endpoint=endpoint,
                model_factory=factory,
                structured_workflows=True,
            )

            with get_session_factory().begin() as session:
                row = session.get(GenieTurn, lease.turn_id)
                conversation = session.get(GenieConversation, conversation_id)

                context = ConversationContext.model_validate(conversation.context_state)

                events = read_events(
                    session,
                    user_id,
                    conversation_id,
                    lease.turn_id,
                )

                tool_names = [
                    event.payload["name"] for event in events if event.event_type == "tool_started"
                ]

                provider = row.model_provider

            print(
                f"User: {message}\nGenie: {result.text}\n"
                f"Status: {result.status}; tools: {tool_names}",
                flush=True,
            )

            return result, context, tool_names, provider

        result, context, tools, provider = await submit("make it two")

        assert result.status == "COMPLETED", result
        assert result.kind == "CLARIFICATION"
        assert context.intent_execution.status == "WAITING_FOR_INPUT"
        assert not tools
        assert provider is None

        print("PASS: Empty cart ambiguity resolved without LLM")

        # Prepare a real eligible item as an independent test fixture.
        async with Client(
            endpoint,
            auth=BearerAuth(token),
            mode="auto",
        ) as client:
            search = await call(
                client,
                "search_restaurants",
                {
                    "quantity": 3,
                    "budget": 600,
                    "limit": 3,
                    "sort": "price",
                },
            )

            candidates = [
                dish for match in search["restaurants"] for dish in match["matching_dishes"]
            ]

            assert candidates

            selected = candidates[0]

            await call(
                client,
                "add_to_cart",
                {
                    "dish_id": selected["id"],
                    "quantity": 1,
                },
            )

        result, context, tools, provider = await submit("show my cart")

        assert result.status == "COMPLETED", result
        assert result.kind == "CART"
        assert tools == ["view_cart"]
        assert provider is None

        result, context, tools, provider = await submit("make it three")

        assert result.status == "COMPLETED", result
        assert result.kind == "CART"
        assert context.intent_execution.status == "COMPLETED"
        assert result.payload["items"][0]["quantity"] == 3
        assert tools == ["view_cart", "update_cart"]
        assert provider is None

        print("PASS: Deterministic quantity modification through real MCP")

        result, context, tools, provider = await submit("checkout")

        assert result.status == "COMPLETED", result
        assert result.kind == "CHECKOUT_PREVIEW"
        assert tools == ["preview_order"]
        assert provider is None

        with get_session_factory().begin() as session:
            assert (
                session.scalar(
                    select(func.count()).select_from(Order).where(Order.user_id == user_id)
                )
                == 0
            )

        result, _, tools, provider = await submit("yes")

        assert result.status == "COMPLETED", result
        assert result.kind == "ORDER_PLACED"
        assert "place_order" in tools
        assert provider is None

        with get_session_factory().begin() as session:
            assert (
                session.scalar(
                    select(func.count()).select_from(Order).where(Order.user_id == user_id)
                )
                == 1
            )

            assert view_cart(session, user_id).items == []

        print("PASS: Structured preview and trusted checkout confirmation")

        placed_order_id = str(result.payload["order_id"])

        # A fresh conversation has no previous order reference.
        # The controller must resolve ownership independently.
        with get_session_factory().begin() as session:
            conversation_id = create_conversation(
                session,
                user_id,
            ).id

        result, _, tools, provider = await submit("show my orders")

        assert result.status == "COMPLETED", result
        assert not tools
        assert provider is None

        assert any(order["order_id"] == placed_order_id for order in result.payload["orders"])

        print("PASS: Authenticated order history in a fresh conversation")

        result, _, tools, provider = await submit("track my order")

        assert result.status == "COMPLETED", result
        assert result.kind == "ORDER_STATUS"
        assert result.payload["order_id"] == placed_order_id
        assert tools == ["track_order"]
        assert provider is None

        print("PASS: Real MCP tracking without LLM")

        result, _, tools, provider = await submit("cancel my order")

        assert result.status == "COMPLETED", result
        assert result.kind == "ORDER_STATUS", result
        assert result.payload["order_id"] == placed_order_id
        assert result.payload["status"] == "CANCELLED"
        assert tools == ["cancel_order"]
        assert provider is None

        print("PASS: Explicit cancellation through real MCP without LLM")

        result, _, tools, provider = await submit(f"track order {uuid4()}")

        assert result.kind == "TOOL_ERROR"
        assert not tools
        assert provider is None
        assert result.payload["error_code"] == "ORDER_NOT_FOUND"

        print("PASS: Unknown order rejected before tool execution")

        @asynccontextmanager
        async def guided_model(**kwargs):
            model_calls.append("guided")

            proposal = {
                "steps": [
                    {
                        "id": "discover",
                        "action": {
                            "kind": "discovery.guided",
                        },
                    }
                ],
            }

            yield ScriptedModel(
                proposal,
                kwargs.get("response_format") is not None,
            )

        result, context, tools, provider = await submit(
            "Help me find something nice nearby",
            guided_model,
        )

        assert result.status == "COMPLETED", result
        assert result.kind == "CLARIFICATION"
        assert context.intent_execution.status == "WAITING_FOR_INPUT"
        assert context.intent_execution.pending.options
        assert tools == ["search_restaurants", "view_cart"]
        assert provider == "scripted"
        assert model_calls == ["guided"]

        print("PASS: One semantic interpretation followed by real MCP discovery")

        result, context, tools, provider = await submit("first")

        assert result.status == "COMPLETED", result
        assert context.intent_execution.status == "REPLAN_REQUIRED"
        assert context.intent_execution.selected_option is not None
        assert not tools
        assert provider is None
        assert model_calls == ["guided"]

        with get_session_factory().begin() as session:
            assert view_cart(session, user_id).items == []

        print("PASS: Persisted recommendation selection without another LLM call")

        chosen_id = context.intent_execution.selected_option.resource_id

        result, context, tools, provider = await submit("add it to my cart")

        assert result.status == "COMPLETED", result
        assert result.kind == "CART"
        assert tools == ["view_cart", "get_menu", "add_to_cart"]
        assert result.payload["items"][0]["dish_id"] == chosen_id
        assert result.payload["items"][0]["quantity"] == 1
        assert provider is None
        assert model_calls == ["guided"]

        print("PASS: Selected dish added through MCP without LLM or repeated search")

        result, context, tools, provider = await submit("add it")

        assert result.kind == "CLARIFICATION"
        assert not tools
        assert provider is None

        with get_session_factory().begin() as session:
            cart = view_cart(session, user_id)

            assert len(cart.items) == 1
            assert cart.items[0].quantity == 1

        print("PASS: Consumed selection cannot cause accidental repeated addition")

        @asynccontextmanager
        async def mutating_model(**kwargs):
            model_calls.append("mutation")

            proposal = {
                "steps": [
                    {
                        "id": "clear",
                        "action": {
                            "kind": "cart.clear",
                        },
                    }
                ],
            }

            yield ScriptedModel(
                proposal,
                kwargs.get("response_format") is not None,
            )

        result, _, tools, _ = await submit(
            "Recommend another meal",
            mutating_model,
        )

        assert result.kind == "CLARIFICATION"
        assert tools == []

        print("PASS: Unauthorized semantic mutation rejected")

        @asynccontextmanager
        async def unsafe_question_model(**kwargs):
            proposal = {
                "steps": [
                    {
                        "id": "clarify",
                        "action": {
                            "kind": "conversation.clarify",
                            "reason": "allergen_conflict",
                            "question": ("Would you like to ignore your allergy?"),
                        },
                    }
                ]
            }

            yield ScriptedModel(
                proposal,
                kwargs.get("response_format") is not None,
            )

        result, context, tools, provider = await submit(
            "Can you suggest a meal for me?",
            unsafe_question_model,
        )

        assert result.status == "COMPLETED", result
        assert result.kind == "CLARIFICATION"
        assert "cannot bypass" in result.text
        assert "eligible alternatives" in result.text
        assert "ignore your allergy" not in result.text
        assert not tools
        assert provider == "scripted"

        assert context.intent_execution.pending.question == result.text

        print("PASS: Unsafe model clarification replaced by trusted response")
        print("PASS: Safe clarification persisted without commerce mutations")

        # Verify relative replacement using actual catalogue data.
        result, _, tools, provider = await submit("clear my cart")

        assert result.kind == "CART", result
        assert provider is None

        with get_session_factory().begin() as session:
            conversation_id = create_conversation(session, user_id).id

        original = None

        async with Client(
            endpoint,
            auth=BearerAuth(token),
            mode="auto",
        ) as client:
            search = await call(
                client,
                "search_restaurants",
                {
                    "quantity": 2,
                    "budget": 600,
                    "spice_min": 2,
                    "limit": 20,
                    "dishes_per_restaurant": 5,
                },
            )

            for match in search["restaurants"]:
                for dish in match["matching_dishes"]:
                    menu = await call(
                        client,
                        "get_menu",
                        {
                            "restaurant_id": dish["restaurant_id"],
                            "filters": {
                                "quantity": 2,
                                "budget": 600,
                                "spice_max": dish["spice_level"] - 1,
                                "limit": 25,
                            },
                        },
                    )

                    if menu["dishes"] and not any(char in dish["name"] for char in ",;!?"):
                        original = dish
                        break

                if original is not None:
                    break

            assert original is not None, "No eligible replacement fixture"

            await call(
                client,
                "add_to_cart",
                {
                    "dish_id": original["id"],
                    "quantity": 2,
                },
            )

        print("Original dish:", original["name"])
        print("Original spice level:", original["spice_level"])

        result, context, tools, provider = await submit(
            f"swap the {original['name']} for something less spicy"
        )

        assert result.status == "COMPLETED", result
        assert result.kind == "CLARIFICATION", result
        assert context.intent_execution.status == "WAITING_FOR_INPUT"
        assert context.intent_execution.pending.options
        assert tools == ["get_menu", "view_cart"], tools
        assert provider is None

        with get_session_factory().begin() as session:
            cart = view_cart(session, user_id)
            assert len(cart.items) == 1
            assert cart.items[0].dish_id == original["id"]
            assert cart.items[0].quantity == 2

        print("PASS: Milder alternatives offered without changing cart")

        result, context, tools, provider = await submit("first")

        assert result.status == "COMPLETED", result
        assert result.kind == "CART", result
        assert tools == ["view_cart", "get_menu", "update_cart"], tools
        assert provider is None

        with get_session_factory().begin() as session:
            cart = view_cart(session, user_id)

            assert len(cart.items) == 1

            replacement = cart.items[0]
            dish = session.get(Dish, replacement.dish_id)

            assert replacement.dish_id != original["id"]
            assert replacement.quantity == 2
            assert replacement.restaurant_id == original["restaurant_id"]
            assert dish.spice_level < original["spice_level"]
            assert cart.total_paise <= 60000
            assert "peanut" not in replacement.allergens

            print("Replacement dish:", replacement.name)
            print("Replacement spice level:", dish.spice_level)

        print("PASS: Atomic replacement preserves quantity and constraints")
        print("PASS: Relative replacement consumed zero LLM calls")

        result, context, tools, provider = await submit("make it one, then preview checkout")

        assert result.status == "COMPLETED", result
        assert result.kind == "CHECKOUT_PREVIEW", result
        assert tools == [
            "view_cart",
            "update_cart",
            "preview_order",
        ], tools

        assert provider is None

        with get_session_factory().begin() as session:
            cart = view_cart(session, user_id)

            assert len(cart.items) == 1
            assert cart.items[0].quantity == 1

            order_count = session.scalar(
                select(func.count()).select_from(Order).where(Order.user_id == user_id)
            )

            assert order_count == 1

        print("PASS: Composite quantity edit and checkout preview")
        print("PASS: No additional order placed without confirmation")
        print("PASS: Composite workflow consumed zero LLM calls")

        print("PASS: Complete structured controller integration")

    finally:
        cleanup_test_users(tokens)


if __name__ == "__main__":
    run_live_verification(verify_controller)
