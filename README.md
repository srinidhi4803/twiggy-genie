# Twiggy Genie

AI-native food ordering through the Model Context Protocol (MCP).

## Implemented

- FastAPI commerce API and PostgreSQL persistence
- Secure authentication and per-user resource isolation
- Validated catalogue ingestion: 120 restaurants and 3000 dishes
- Constraint-aware search and delivery ETA calculation
- Transactional carts and atomic cart edits
- Secure, expiring checkout confirmations
- Independent approval for orders above INR 2000
- Persistent order lifecycle simulator
- Authenticated server using the official MCP Python SDK

Genie agent, frontend, intent evaluations and deployment are in progress.

## Local setup

Requirements: Python 3.11, UV and Docker.

Copy .env.example to .env and configure matching database credentials.

    docker compose up -d --wait
    uv sync --locked
    uv run --locked alembic upgrade head

Extract the supplied dataset into data/raw/twiggy_genie_v1.

    uv run --locked python -m backend.catalogue.ingestion --source data/raw/twiggy_genie_v1

Start the application:

    uv run --locked uvicorn backend.main:app --host 127.0.0.1 --port 8000

Start the order worker in a separate terminal:

    uv run --locked python -m backend.orders.worker

API documentation: http://127.0.0.1:8000/docs

## MCP connection

- Endpoint: http://127.0.0.1:8000/mcp
- Transport: Streamable HTTP
- Authentication: Authorization: Bearer TOKEN
- Official MCP Python SDK 2.4.0

### Evaluation token

POST /api/eval/token with a JSON profile:

    {
      "diet": "veg",
      "allergens": ["peanut"],
      "city": "Bengaluru",
      "budget": 300
    }

The endpoint creates a fresh user and returns only the token field.
Pass the returned token in the MCP Authorization header.

PowerShell example:

    $response = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/eval/token" -Method Post -ContentType "application/json" -Body '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":300}'
    $token = $response.token

Never commit tokens to Git.

### MCP tools

| Tool | Purpose |
| --- | --- |
| search_restaurants | Find eligible restaurants and dishes |
| get_menu | Retrieve eligible menu dishes |
| add_to_cart | Add a validated dish |
| view_cart | Retrieve current cart |
| update_cart | Change quantity, remove, replace or clear |
| preview_order | Generate checkout confirmation |
| place_order | Place a confirmed order |
| track_order | Retrieve order timeline |
| cancel_order | Cancel an eligible order |

All tools have typed inputs and structured outputs.

### Client verification

Verified with the official Python SDK using modern and legacy protocols,
and official MCP Inspector CLI 2.20.0.

The supplied catalogue returned D2114, Mysore Masala Dosa (Regular),
at INR 272 with a simulated 20-minute ETA under vegetarian, peanut
exclusion and INR 300 constraints.

    uv run --locked python -m scripts.mcp_live_smoke

On Windows, the Inspector smoke test requires Node 22.23.4 and
Inspector 2.20.0 inside data/generated/mcp-inspector.

    uv run --locked python -m scripts.mcp_inspector_smoke

Both scripts start a real local HTTP server and clean up temporary users.

### Security boundaries

MCP bearer credentials are verified on every HTTP exchange.
User identities are never accepted as tool arguments.

Checkout confirmation IDs are bound to the user, cart and checkout
snapshot, and expire after five minutes.

External MCP clients must obtain user consent before calling place_order.
Genie will enforce this consent boundary in its own orchestration.

The integration uses pre-issued bearer tokens, not full OAuth discovery.
Public deployment requires HTTPS and appropriate host/origin configuration.

## Testing

    uv run --locked ruff check backend tests migrations scripts
    uv run --locked pytest -q -W error
    uv run --locked alembic check

Verified: 92 automated tests pass.

CI uses synthetic fixtures. Live smoke tests require the supplied catalogue.

See ARCHITECTURE.md for the system design.

## Genie execution foundation

- Persistent conversations, turns and tool events.
- Authenticated MCP client and controlled tool execution.
- Encrypted checkout credentials.
- Explicit consent and independent high-value approval.
- Trusted order placement outside the LLM tool interface.
- Transactional recovery of interrupted operations.

Live verification:

    uv run --locked python -m scripts.genie_mcp_smoke

Requires the seeded catalogue and a securely configured
GENIE_CONFIRMATION_KEY in the local .env file.

LLM orchestration, web application and intent evaluation remain
the next implementation milestones.

## LLM providers

Genie supports Groq and Google Gemini through a common model interface.
The current verified default is GPT-OSS 120B through Groq.

Provider credentials are configured locally and excluded from Git.

The model requests tools through native function calling. Actual tool
execution is controlled by the application and uses the authenticated
MCP endpoint.

Verify the live model integration:

    uv run --locked python -m scripts.genie_model_mcp_smoke

## Genie conversational agent

Genie supports natural-language discovery, multi-turn cart edits,
clarification, checkout previews, explicit confirmation and tracking.

Conversation events are streamed over authenticated Server-Sent Events,
including tool starts, results, checkout previews and final responses.

Live verification:

    uv run --locked python -m scripts.genie_conversation_smoke
    uv run --locked python -m scripts.genie_api_smoke

The verified backend currently has 144 passing automated tests.
Benchmark evaluation of the supplied intent dataset is still pending.
