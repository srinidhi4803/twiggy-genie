# Twiggy Genie

AI-native food ordering through the Model Context Protocol (MCP).

Twiggy Genie allows customers to discover food, manage their cart,
confirm orders and track deliveries through natural-language
conversations or external MCP-compatible assistants.

## Features

- Secure authentication and persistent customer profiles.
- Catalogue containing 120 restaurants and 3,000 dishes.
- Dietary, allergen, price, rating and delivery-time filtering.
- Authenticated MCP server with typed tools.
- Hybrid Genie agent using LangChain and LangGraph.
- Multi-turn cart management and contextual intent resolution.
- Deterministic exact and partial restaurant-name discovery.
- Restaurant menu retrieval without LLM inference for recognized requests.
- Meal category discovery and contextual food recommendations.
- Deterministic cart additions and contextual cart modifications.
- Cart-specific reusable budget authorization.
- Saved customer allergen reference resolution.
- Strict structured intent extraction for Groq GPT OSS.
- Safe model-provider failure diagnostics.
- Shared recommendation and alternative-selection policy.
- Explicit checkout confirmation and high-value approval.
- Streaming chat, visible tool activity and live cart.
- Persistent conversation history and simulated order tracking.

## Technology stack

| Layer | Technology |
| --- | --- |
| Frontend | Next.js, React, TypeScript |
| Backend | Python 3.11, FastAPI |
| Database | PostgreSQL, SQLAlchemy, Alembic |
| MCP | Official Python MCP SDK, Streamable HTTP |
| Semantic interpretation | LangChain |
| Workflow orchestration | LangGraph |
| Model providers | Ollama, OpenAI, Groq, Gemini |
| Infrastructure | Docker |
| Testing | Pytest, Playwright, TypeScript tests |

## Architecture

    External AI assistants --> MCP server
                                    |
    Next.js --> Genie controller --> MCP server
                     |              |
             LangChain / LangGraph |
                                    v
                          Commerce services
                                    |
                          Backend guardrails
                                    |
                              PostgreSQL
                                    ^
                             Order worker

The language model interprets unresolved natural-language requests.
Validated deterministic workflows execute commerce operations.

Authentication, dietary restrictions, allergens, budgets and checkout
authorization are enforced independently of the language model.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the detailed design.

## Evaluation results

Historical 40-intent evaluation baseline: 24 December 2026.

Evaluation revision: cb3a5d6.
Latest documented application revision: 28abc7b.

The baseline metrics below have not been recomputed after the
subsequent application enhancements.

| Metric | Result |
| --- | ---: |
| Sample intents evaluated | 40 |
| Passed | 36 |
| Task success | 90.0% |
| Constraint violations | 0 |
| Average MCP tool calls | 2.77 |
| Average end-to-end latency | 10.51 seconds |
| Total input tokens | 12,266 |
| Total output tokens | 4,379 |
| External inference charges | USD 0.00 |

Model: qwen3.6:27b through Ollama.

Local hardware, electricity and operating costs are excluded.
Results are from the supplied sample intents, not official hidden tests.

See [EVALUATION.md](EVALUATION.md) for methodology, reproducibility
and analysis of the four unsuccessful cases.

## Local setup

### Prerequisites

- Python 3.11
- UV package manager
- Docker and Docker Compose
- Node.js 22.23.4
- Configured LLM provider
- Supplied challenge dataset

### 1. Configure the backend

Copy `.env.example` to `.env` and configure the database credentials.

    docker compose up -d --wait
    uv sync --locked
    uv run --locked alembic upgrade head

Extract the supplied catalogue to `data/raw/twiggy_genie_v1`.

    uv run --locked python -m backend.catalogue.ingestion --source data/raw/twiggy_genie_v1

### 2. Configure Genie

Set the following in the backend `.env`:

    GENIE_STRUCTURED_WORKFLOWS=true
    GENIE_GOAL_COMPILER=true
    GENIE_MODEL_PROVIDER=ollama
    GENIE_MODEL_NAME=qwen3.6:27b
    OLLAMA_BASE_URL=http://127.0.0.1:11434/v1
    GENIE_MCP_URL=http://127.0.0.1:8000/mcp

Adjust the endpoint according to the actual Ollama server.

Generate a secure Fernet key:

    uv run --locked python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

Store the generated key as `GENIE_CONFIRMATION_KEY` in `.env`.

Hosted providers can be configured using their corresponding
model names and server-side API credentials.

Never commit `.env`, API keys or authentication tokens.

### 3. Start the backend

    uv run --locked uvicorn backend.main:app --host 127.0.0.1 --port 8000

API documentation: http://127.0.0.1:8000/docs

### 4. Start the order simulator

In another terminal:

    uv run --locked python -m backend.orders.worker

### 5. Start the frontend

Copy `frontend/.env.example` to `frontend/.env.local`.

    BACKEND_URL=http://127.0.0.1:8000
    APP_ORIGIN=http://localhost:3000

Install and start:

    cd frontend
    npm ci
    npm run dev

Open http://localhost:3000.

## MCP integration

- Endpoint: http://127.0.0.1:8000/mcp
- Transport: Streamable HTTP
- Authentication: Authorization: Bearer TOKEN

### Evaluation token

The required endpoint creates a fresh evaluation user:

    POST /api/eval/token

Example request:

    {
      "diet": "veg",
      "allergens": ["peanut"],
      "city": "Bengaluru",
      "budget": 300
    }

Response:

    {
      "token": "<evaluation-bearer-token>"
    }

PowerShell example:

    $base = "http://127.0.0.1:8000"

    $response = Invoke-RestMethod `
        -Uri "$base/api/eval/token" `
        -Method Post `
        -ContentType "application/json" `
        -Body '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":300}'

    $token = $response.token

Configure an MCP client with the `/mcp` endpoint and the returned
token in its Authorization header.

External MCP tool execution does not require access to our LLM keys.

### Available tools

| Tool | Purpose |
| --- | --- |
| search_restaurants | Discover eligible restaurants and dishes |
| get_menu | Retrieve eligible menu items |
| add_to_cart | Add a validated dish |
| view_cart | Retrieve the current cart |
| update_cart | Modify, replace, remove or clear cart items |
| preview_order | Generate checkout preview and confirmation ID |
| place_order | Place an authorized order |
| track_order | Retrieve order status and timeline |
| cancel_order | Cancel eligible orders |

All tools expose typed inputs and structured outputs.

### Checkout security

Confirmation IDs are bound to the authenticated user, cart
and exact checkout snapshot. They expire after five minutes.

External MCP clients must acquire user consent before calling
`place_order`. Genie independently enforces conversational consent.

Orders above INR 2000 require separate high-value approval.
Independent high-value approval is not exposed as an MCP tool.

Repeated valid placement requests cannot create duplicate orders.

The integration uses bearer tokens, not full OAuth discovery.

### MCP verification

Verified using the official MCP SDK and MCP Inspector.

    uv run --locked python -m scripts.mcp_live_smoke

    uv run --locked python -m scripts.mcp_inspector_smoke

The Inspector smoke test requires its previously configured
Node.js and MCP Inspector environment.

## Testing

Backend regression:

    uv run --locked ruff check backend tests scripts migrations evals
    uv run --locked pytest -q -W error
    uv run --locked alembic check

Latest reported backend regression: 416 tests passed in 19.15 seconds.

The latest run used `uv run --locked pytest -q`.

Additional live MCP verification confirmed exact and partial restaurant
discovery, dietary and allergen filtering, budget compliance and
zero LLM invocations for the tested restaurant-menu requests.

Frontend verification:

    cd frontend
    npm run lint
    npm run typecheck
    npm run test
    npm run build

Additional live integration verification:

    uv run --locked python -m scripts.genie_graph_smoke
    uv run --locked python -m scripts.genie_structured_controller_smoke
    uv run --locked python -m scripts.frontend_gateway_smoke

Live browser smoke testing is available through Playwright:

    uv run --locked python -m scripts.frontend_browser_smoke

Browser verification requires an installed supported browser.

## Run evaluations

With the seeded catalogue and configured provider:

    uv run --locked python -m evals.run

Run selected cases:

    uv run --locked python -m evals.run --ids 1 2 5 6

The evaluator generates detailed JSON reports containing scores,
tool evidence, latency, token usage and inference cost.

## Deployment status

Local application and integration verification have been performed.

Render startup support is implemented through
`scripts/render_start.sh` for the API and order simulator.

Public deployment readiness and production verification are
separate from local regression results.

Public deployment requires HTTPS, production database configuration,
secure model credentials and appropriate MCP host/origin settings.

All food orders and delivery transitions are simulated.
No real payments or restaurant transactions are performed.

## Example conversational workflows

| User request | Genie behavior |
| --- | --- |
| What are available in Masala Point 100? | Resolve the restaurant and retrieve its eligible menu |
| Search Masala Point | Resolve the partial restaurant name |
| Masala Point 100 | Recognize the restaurant-name-only request |
| Search biryani | Execute normal food discovery |
| Add a recommended item | Resolve the selection and validate the cart mutation |
| Approve a quoted budget | Apply authorized cart-specific budget handling |

Restaurant names above are examples from the supplied catalogue,
not hardcoded application requirements.

Discovery does not itself modify the cart.
Budget approval remains separate from checkout consent.

### Independent public MCP regression (candidate)

The official brief says hidden tests connect directly to the remote MCP endpoint.
The separate black-box suite uses only `POST /api/eval/token` and `/mcp`.
It does not import the application, use its database, or call an LLM.

Run the data-only preflight (no network or orders):

```bash
python -m evals.mcp_external --dataset data/raw/twiggy_genie_v1
```

Run against a **seeded staging instance with simulated orders only**:

```bash
python -m evals.mcp_external --base-url http://127.0.0.1:8000 \
  --dataset data/raw/twiggy_genie_v1 --run-simulated-orders \
  --report data/generated/evaluations/mcp-external.json
```

The 15 independent scenarios cover typed discovery, metadata and ETA, diet/allergen
traps, budget and quantities, all eight injected descriptions, cart restrictions,
invalid/stale confirmation, replay, tracking, user isolation and high-value refusal.
The suite verifies the high-value **blocking** behavior only; the positive
remote second-confirmation path is still an architecture decision. It creates fresh
evaluation users and simulated orders; use isolated staging and normal evaluation
data cleanup. No official hidden-test accuracy is claimed.

External assistants should use `dish_query` for a named dish, not a full sentence.
For named restaurant lookup use `restaurant_name` or `restaurant_id`. For updates to
an existing cart, request `respect_cart=true` and pass `constraints_to_carry` into
cart mutations. These optional fields preserve existing required call signatures.
Search budgets do not reserve remaining cart capacity: inspect `view_cart` and
validate the final combined total. A zero-result response is not permission to
change cities, ignore an allergy or silently substitute unrelated food.

## Optional group-order planning

The nine core MCP tools remain unchanged. Two group-specific tools are enabled by
default; set `MCP_GROUP_ORDERS_ENABLED=false` if a strict nine-tool integration
requires only the base contract. Existing built-in Genie ordinary-order routes
continue to use the original core tools.

- `plan_group_order(request)` is read-only: it plans all participants at one
  restaurant, using the authenticated host's real catalogue and profile. It
  supports separate dish/meal choices, quantity, spice, diet, allergens and
  per-person budget, plus overall budget, ETA and an informational equal or
  itemized split. The strictest diet and combined allergens apply across the
  entire shared cart. It minimizes total eligible cost; no mixed incompatible
  diets or cross-restaurant orders.
- `apply_group_order(group_plan_token)` stages the exact accepted plan atomically
  in an empty cart using the existing cart policy. The five-minute opaque plan
  is user-, profile-, cart-version- and catalogue-bound. It cannot authorize
  a budget increase or checkout.
- Continue with `preview_order` and the ordinary explicit order confirmation,
  including independent trusted approval for totals above INR 2,000. The plan
  only divides an illustrative bill in paise; it does not collect participant
  payments. Split allocations are valid for the staged cart version only.
- Account-authenticated REST routes: `POST /api/cart/group/plan` and
  `POST /api/cart/group/apply` (the latter accepts `group_plan_token`).

Example group-plan tool arguments:

```json
{
  "request": {
    "participants": [
      {"participant_id": "A", "meal_type": "dinner", "diet": "veg",
       "allergens": ["peanut"], "budget": 350, "quantity": 1},
      {"participant_id": "B", "meal_type": "dinner", "allergens": ["dairy"],
       "spice_min": 3, "budget": 350, "quantity": 1}
    ],
    "budget": 700,
    "max_eta_minutes": 40,
    "split_mode": "by_item"
  }
}
```

A `BUDGET_APPROVAL_REQUIRED` result provides only the minimum feasible price,
not an actionable plan token. A trusted account budget change and new plan are
needed. A `NO_FEASIBLE_PLAN` or `CART_NOT_EMPTY` result never changes the cart.

## Collaborative group rooms (web app)

The **Group order** button opens a shared room workspace. The organizer creates a
room, copies an expiring invitation link, and shares it with intended participants.
The same application origin is required; localhost links are usable on that
machine, while deployed links use the deployed application origin. Invitees sign
in or create an account, explicitly join, and confirm their own food preferences
and readiness. The organizer sees joined account emails; other participants do
not see private member preferences or the organizer's street address. Account
email is a unique normalized identifier, while memberships use immutable user IDs.
Mailbox ownership is not separately verified.

The organizer's saved delivery address is authoritative. With every participant
ready, the organizer builds and reviews a shared plan, then stages the exact
allocation into their empty cart. Member and profile changes invalidate pending
plans. Saved diet/allergens and individual budgets cannot be relaxed by room
preferences. Existing checkout and independent high-value approval remain
unchanged. Member allocations are frozen once staged; later changes to group
requirements require clearing the cart and planning again. The displayed split
is valid for the exact staged cart version only. The organizer pays once;
there are no individual payments or automatically sent emails.

The **Plan manually** option keeps the prior RC9B one-person group planner.
Collaborative endpoints use trusted, authenticated /api/groups REST routes
and do not add or change MCP tools. Invite/plan capabilities are never placed
in server URL paths or query strings; browser invitation links use URL fragments,
and authenticated requests send the opaque token in the JSON body.

## RC12 collaborative ordering and evaluation

The current release supports persistent invitation-based group
chats, individual budgets and organizer-controlled checkout.

See EVALUATION.md for the latest 40-intent evaluation,
MCP guardrails and trusted approval results, and ARCHITECTURE.md
for the shared-chat implementation.
