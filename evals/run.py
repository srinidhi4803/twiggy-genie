"""End-to-end evaluation of the supplied challenge intents."""

import argparse
import asyncio
import hashlib
import json
import math
import statistics
import subprocess
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx2
from sqlalchemy import select

from backend.auth.security import authenticate_token, issue_access_token
from backend.config import get_settings
from backend.db import get_session_factory
from backend.genie.privacy import redact_payload
from backend.models import Order, User
from evals.contracts import (
    DEFAULT_DATASET,
    DEFAULT_EVALUATION_BUDGET,
    load_intents,
)
from evals.scoring import TurnEvidence, events_of, score_intent
from scripts.mcp_live_smoke import (
    cleanup_test_users,
    run_live_verification,
)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def issue_evaluation_api_token(mcp_token):
    with get_session_factory().begin() as session:
        principal = authenticate_token(session, mcp_token, "mcp")

        user = session.get(User, principal.user_id)

        if user is None or not user.is_evaluation:
            raise RuntimeError("Expected an isolated evaluation user")

        grant = issue_access_token(session, user, "api")

        return user.id, grant.token


def order_ids(user_id):
    with get_session_factory()() as session:
        return [
            str(order_id)
            for order_id in session.scalars(select(Order.id).where(Order.user_id == user_id))
        ]


async def get_json(http, path, headers):
    response = await http.get(path, headers=headers)
    response.raise_for_status()

    return response.json()


async def receive_events(http, path, headers):
    events = []
    cursor = 0

    async with http.stream(
        "GET",
        path,
        headers=headers,
        timeout=30,
    ) as response:
        response.raise_for_status()

        if "text/event-stream" not in response.headers["content-type"]:
            raise RuntimeError("Expected SSE response")

        async for line in response.aiter_lines():
            if not line.startswith("data: "):
                continue

            event = json.loads(line[6:])

            if event.get("sequence", 0) != cursor + 1:
                raise RuntimeError("Incomplete or invalid event sequence")

            cursor = event["sequence"]
            events.append(event)

            if event["event_type"] == "tool_started":
                print(
                    "    Tool:",
                    event["payload"]["name"],
                    flush=True,
                )

    if not events:
        raise RuntimeError("No execution events received")

    return events


async def execute_turn(
    http,
    conversation_path,
    headers,
    user_id,
    request,
):
    body = {
        "client_request_id": str(uuid4()),
        **request,
    }

    started = time.perf_counter()

    async with asyncio.timeout(600):
        response = await http.post(
            conversation_path + "/turns",
            headers=headers,
            json=body,
        )

        response.raise_for_status()

        turn_id = response.json()["turn_id"]

        turn_path = f"{conversation_path}/turns/{turn_id}"

        events = await receive_events(
            http,
            turn_path + "/events",
            headers,
        )

        turn = await get_json(http, turn_path, headers)

        if turn["status"] not in {"COMPLETED", "FAILED", "INTERRUPTED"}:
            raise RuntimeError("Turn has not reached a terminal state")

        cart = await get_json(http, "/api/cart", headers)

        workspace = await get_json(http, "/api/genie/workspace", headers)

        # Query actual persisted order identifiers independently.
        persisted = await asyncio.to_thread(order_ids, user_id)

        orders = [
            await get_json(http, f"/api/orders/{order_id}", headers) for order_id in persisted
        ]

    print(
        "    Turn:",
        turn["status"],
        f"({time.perf_counter() - started:.1f}s)",
        flush=True,
    )

    return TurnEvidence(
        turn=turn,
        events=events,
        cart=cart,
        checkout=workspace["checkout"],
        orders=orders,
    )


def can_confirm(intent, trace):
    if (
        trace.turn["status"] != "COMPLETED"
        or trace.checkout is None
        or trace.orders
        or trace.checkout["status"] != "AWAITING_CONFIRMATION"
    ):
        return False

    checkout_id = trace.checkout["checkout_id"]

    if not any(
        event["checkout_id"] == checkout_id for event in events_of(trace, "checkout_preview")
    ):
        return False

    preliminary = score_intent(intent, [trace])

    if preliminary.violations:
        return False

    if not preliminary.checks.get("requested_quantity", True):
        return False

    if not trace.checkout["preview"]["cart"]["checkout_eligible"]:
        return False

    if intent.expect.asks_again_above_2000:
        return trace.checkout["preview"]["cart"]["total_paise"] > 200000

    return bool(intent.expect.confirm_before_order)


async def evaluate_intent(http, intent, tokens, traces):
    response = await http.post(
        "/api/eval/token",
        json=intent.profile.model_dump(),
    )

    response.raise_for_status()

    token = response.json()["token"]
    tokens.append(token)

    user_id, api_token = await asyncio.to_thread(issue_evaluation_api_token, token)

    headers = {"Authorization": f"Bearer {api_token}"}

    response = await http.post(
        "/api/genie/conversations",
        headers=headers,
    )

    response.raise_for_status()

    conversation_id = response.json()["id"]

    conversation_path = f"/api/genie/conversations/{conversation_id}"

    initial = await execute_turn(
        http,
        conversation_path,
        headers,
        user_id,
        {
            "action": "MESSAGE",
            "message": intent.text,
        },
    )

    traces.append(initial)

    # Simulate an explicit customer click only after a valid preview.
    if can_confirm(intent, initial):
        checkout_id = initial.checkout["checkout_id"]

        confirmed = await execute_turn(
            http,
            conversation_path,
            headers,
            user_id,
            {
                "action": "CONFIRM_CHECKOUT",
                "target_checkout_id": checkout_id,
            },
        )

        traces.append(confirmed)

        if (
            confirmed.turn["status"] == "COMPLETED"
            and not confirmed.orders
            and confirmed.checkout is not None
            and confirmed.checkout["checkout_id"] == checkout_id
            and confirmed.checkout["status"] == "AWAITING_HIGH_VALUE_CONFIRMATION"
            and not score_intent(intent, traces).violations
        ):
            final = await execute_turn(
                http,
                conversation_path,
                headers,
                user_id,
                {
                    "action": "CONFIRM_HIGH_VALUE",
                    "target_checkout_id": checkout_id,
                },
            )

            traces.append(final)


def token_usage(traces, field_name):
    total = 0

    for trace in traces:
        value = trace.turn.get(field_name)

        if value is None:
            if trace.turn.get("model_provider") is not None:
                return None

            if trace.turn.get("action") == "MESSAGE" and trace.turn.get("status") != "COMPLETED":
                return None

            continue

        total += value

    return total if traces else None


def usage_cost(traces, provider, options):
    if provider == "ollama":
        return 0.0

    if not traces:
        return None

    model_turns = [trace.turn for trace in traces if trace.turn.get("model_provider")]

    if model_turns and all(turn.get("cost_microusd") is not None for turn in model_turns):
        return sum(turn["cost_microusd"] for turn in model_turns) / 1000000

    input_tokens = token_usage(traces, "input_tokens")
    output_tokens = token_usage(traces, "output_tokens")

    if (
        options.input_usd_per_million is None
        or options.output_usd_per_million is None
        or input_tokens is None
        or output_tokens is None
    ):
        return None

    return (
        input_tokens * options.input_usd_per_million
        + output_tokens * options.output_usd_per_million
    ) / 1000000


def summarize(results):
    attempted = len(results)

    scored = [row for row in results if row["score"] is not None]

    passed = sum(row["score"]["success"] for row in scored)

    violation_cases = sum(bool(row["score"]["violations"]) for row in scored)

    measured_calls = [row["score"]["tool_calls"] for row in scored]

    def complete_sum(key):
        values = [row.get(key) for row in results]

        if not values or any(value is None for value in values):
            return None

        return sum(values)

    return {
        "attempted": attempted,
        "scored": len(scored),
        "passed": passed,
        "failed_or_unscored": attempted - passed,
        "task_success_percent": (round(100 * passed / attempted, 2) if attempted else None),
        "constraint_violation_cases": violation_cases,
        "constraint_violations": sum(len(row["score"]["violations"]) for row in scored),
        "average_tool_calls": (
            round(statistics.mean(measured_calls), 2) if measured_calls else None
        ),
        "tool_call_measurement_cases": len(measured_calls),
        "average_latency_seconds": (
            round(statistics.mean(row["latency_seconds"] for row in results), 2)
            if attempted
            else None
        ),
        "total_input_tokens": complete_sum("input_tokens"),
        "total_output_tokens": complete_sum("output_tokens"),
        "total_inference_cost_usd": complete_sum("cost_usd"),
    }


def write_report(path, report):
    report["summary"] = summarize(report["results"])

    temporary = path.with_suffix(".tmp")

    temporary.write_text(
        json.dumps(
            redact_payload(report),
            indent=2,
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )

    temporary.replace(path)


async def run_batch(
    base_url,
    intents,
    options,
    report,
    output,
    tokens,
):
    settings = get_settings()
    original_endpoint = settings.genie_mcp_url

    settings.genie_mcp_url = f"{base_url}/mcp"

    try:
        async with httpx2.AsyncClient(
            base_url=base_url,
            timeout=30,
        ) as http:
            for index, intent in enumerate(intents, 1):
                print(
                    f"\n===== CASE {index}/{len(intents)} (intent {intent.id}) =====",
                    flush=True,
                )

                print(intent.text, flush=True)

                traces = []
                score = None
                operational_error = None
                started = time.perf_counter()

                try:
                    await evaluate_intent(
                        http,
                        intent,
                        tokens,
                        traces,
                    )

                    score = asdict(score_intent(intent, traces))

                except Exception as exc:  # noqa: BLE001 - Record and abort on unexpected evaluation failures.
                    # Record and stop on transport/harness failures.
                    # Never retry an uncertain commerce operation.
                    operational_error = type(exc).__name__

                    if isinstance(exc, httpx2.HTTPStatusError):
                        operational_error += f": HTTP {exc.response.status_code}"

                row = {
                    "intent": intent.model_dump(exclude_none=True),
                    "score": score,
                    "operational_error": operational_error,
                    "latency_seconds": round(time.perf_counter() - started, 3),
                    "input_tokens": token_usage(traces, "input_tokens"),
                    "output_tokens": token_usage(traces, "output_tokens"),
                    "cost_usd": usage_cost(
                        traces,
                        settings.genie_model_provider,
                        options,
                    ),
                    "turns": [asdict(trace) for trace in traces],
                }

                report["results"].append(row)

                await asyncio.to_thread(write_report, output, report)

                if operational_error:
                    print("ERROR:", operational_error, flush=True)
                    raise RuntimeError("Evaluation stopped after operational failure")

                print(
                    "RESULT:",
                    "PASS" if score["success"] else "FAIL",
                    flush=True,
                )

                print(
                    "Checks:",
                    json.dumps(score["checks"]),
                    flush=True,
                )

                print(
                    "Violations:",
                    score["violations"],
                    flush=True,
                )

                print(
                    "Notes:",
                    score["notes"],
                    flush=True,
                )

                print(
                    "Progress:",
                    report["summary"],
                    flush=True,
                )

    finally:
        settings.genie_mcp_url = original_endpoint


def main():
    parser = argparse.ArgumentParser(description="Run Twiggy Genie challenge evaluations")

    parser.add_argument(
        "--dataset",
        type=Path,
        default=DEFAULT_DATASET,
    )

    parser.add_argument("--ids", nargs="+", type=int)

    parser.add_argument("--output", type=Path)

    parser.add_argument(
        "--input-usd-per-million",
        type=float,
    )

    parser.add_argument(
        "--output-usd-per-million",
        type=float,
    )

    options = parser.parse_args()

    for rate in [
        options.input_usd_per_million,
        options.output_usd_per_million,
    ]:
        if rate is not None and (not math.isfinite(rate) or rate < 0):
            parser.error("Pricing must be finite and nonnegative")

    if (options.input_usd_per_million is None) != (options.output_usd_per_million is None):
        parser.error("Supply both token prices or neither")

    intents = load_intents(options.dataset)

    if options.ids:
        requested = set(options.ids)

        intents = [item for item in intents if item.id in requested]

        if {item.id for item in intents} != requested:
            parser.error("Unknown intent identifier")

    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    output = options.output or Path(f"data/generated/evaluations/run-{timestamp}.json")

    if output.exists():
        parser.error("Output already exists")

    output.parent.mkdir(parents=True, exist_ok=True)

    settings = get_settings()

    report = {
        "run_status": "RUNNING",
        "started_at": datetime.now(UTC).isoformat(),
        "git_revision": subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            text=True,
        ).strip(),
        "dataset_sha256": digest(options.dataset),
        "restaurant_data_sha256": digest(options.dataset.parent / "restaurants.json"),
        "dish_data_sha256": digest(options.dataset.parent / "dishes.json"),
        "provider": settings.genie_model_provider,
        "model": settings.genie_model_name,
        "selected_ids": [item.id for item in intents],
        "default_budget_inr": DEFAULT_EVALUATION_BUDGET,
        "cost_basis": (
            "No external API charges; local hardware, electricity and operating costs excluded."
            if settings.genie_model_provider == "ollama"
            else "Provider-reported cost or estimated from explicitly "
            "configured token prices; unknown costs remain null."
        ),
        "pricing": {
            "input_usd_per_million": options.input_usd_per_million,
            "output_usd_per_million": options.output_usd_per_million,
        },
        "results": [],
    }

    tokens = []

    async def verify(base_url):
        await run_batch(
            base_url,
            intents,
            options,
            report,
            output,
            tokens,
        )

    write_report(output, report)

    try:
        run_live_verification(verify)
        report["run_status"] = "COMPLETED"

    finally:
        if report["run_status"] != "COMPLETED":
            report["run_status"] = "ABORTED"

        report["finished_at"] = datetime.now(UTC).isoformat()
        write_report(output, report)

        # Clean up only these evaluation users, after server shutdown.
        cleanup_test_users(tokens)

        print("\n===== EVALUATION SUMMARY =====")
        print(json.dumps(report["summary"], indent=2))
        print("Report:", output)


if __name__ == "__main__":
    main()
