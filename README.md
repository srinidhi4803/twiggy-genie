# Twiggy Genie

**AI-native food ordering through the Model Context Protocol (MCP)**

Twiggy Genie lets customers discover eligible food, manage a cart, preview and explicitly confirm an order, and track simulated delivery through a conversational web app or an external MCP-compatible assistant. RC12 also supports invitation-based collaborative group ordering with personal and shared budgets.

**All orders are simulated. No real payments or restaurant transactions occur.**

## Live application and evaluation access

| Resource | URL |
| --- | --- |
| Web app | [https://twiggy-genie-6sy7.vercel.app/](https://twiggy-genie-6sy7.vercel.app/) |
| Public backend | [https://twiggy-genie-fm1c.onrender.com](https://twiggy-genie-fm1c.onrender.com) |
| Remote MCP | [https://twiggy-genie-fm1c.onrender.com/mcp](https://twiggy-genie-fm1c.onrender.com/mcp) |
| Evaluation token | `POST https://twiggy-genie-fm1c.onrender.com/api/eval/token` |
| REST API documentation | [https://twiggy-genie-fm1c.onrender.com/docs](https://twiggy-genie-fm1c.onrender.com/docs) |
| Service checks | [Health](https://twiggy-genie-fm1c.onrender.com/health) · [Readiness](https://twiggy-genie-fm1c.onrender.com/ready) |
| Public repository | [srinidhi4803/twiggy-genie](https://github.com/srinidhi4803/twiggy-genie) |

The hosted URLs are the project deployment addresses. The evaluation report below is from the recorded local RC12 run, not a measured performance claim for the public deployment.

### Test logins
Role             Email                               Password
----             -----                               --------
Evaluator Host   twiggy.evaluator.host@example.com   Twiggy!e91323ba242f4da7a7ae4e8112087e80
Evaluator Member twiggy.evaluator.member@example.com Twiggy!426e6bfc3d0b453f8f3fc1ecb9dcc25c


Dedicated evaluator demo accounts are to be created and verified on the live application before submission. Until then, the web app supports signup with a new test-only account. Automated MCP evaluations do not need a web login: use the fresh-user token endpoint described under [MCP integration](#mcp-integration).

Do not use personal accounts, real payment details or private credentials for the demo.

## Contents

- [Feature status](#feature-status)
- [Architecture and design](#architecture-and-design)
- [Latest RC12 evaluation](#latest-rc12-evaluation)
- [Local setup](#local-setup)
- [MCP integration](#mcp-integration)
- [Example workflows](#example-workflows)
- [Collaborative group ordering](#collaborative-group-ordering)
- [Testing and evaluations](#testing-and-evaluations)
- [Deployment and limitations](#deployment-and-limitations)
- [AI usage log](#ai-usage-log)

## Feature status

| Brief | Feature | Status |
| --- | --- | --- |
| M1 | Signup, login, saved profile (address, diet, allergens, budget), user-scoped cart/order | Implemented |
| M2 | Seeded catalogue (120 restaurants, 3,000 dishes), cuisine/diet/allergen/price/rating/ETA filters, closed restaurant policy, simulated order lifecycle | Implemented |
| M3 | MCP Streamable HTTP, per-user bearer authentication, typed tools, required evaluation-token endpoint and checkout confirmation IDs | Implemented |
| M4 | Hybrid natural-language Genie, multi-turn references and edits, focused clarification, grounded cart preview and trusted confirmation | Implemented |
| M5 | Backend diet/allergen/budget guardrails, prompt-injection resistance, additional approval above ₹2,000 | Implemented |
| M6 | Reproducible 40-intent end-to-end evaluator, tool/latency/token/cost reports | Implemented |
| G1 | SSE chat responses, visible tool activity, live cart | Implemented |
| G2 | Preference-based recommendations using delivered-order history | Implemented |
| G3 | Simulated order status/timeline in web app | Partial: order detail is refreshed by polling, not pushed into chat through a dedicated SSE/WebSocket order channel |
| Bonus | Authenticated invitations, collaborative lobby/shared chat, participant selections, budget and bill allocation, organizer checkout | Implemented; full multi-account browser walkthrough still requires verification |
| Bonus | Dedicated voice ordering, weather/time-based recommendations | Not implemented or verified as complete features |
| Bonus | Hinglish | Language guidance exists in a model path; full bilingual behavior not independently verified |

Feature status reflects the RC12 implementation. Local results and hosted verification are distinct. External MCP-only clients cannot independently grant extra spending or high-value checkout authorization; the trusted approval path is separate by design.

## Architecture and design

```mermaid
flowchart LR
    U["Web customer"] --> W["Next.js workspace / server gateway"]
    W --> G["Genie conversation controller"]
    W --> C["Collaborative group REST API"]
    G --> R{"Deterministic resolution possible?"}
    R -->|Yes| P["Validated action plan or local result"]
    R -->|No| L["LangChain structured semantic extraction"]
    L --> A["Intent compiler + authority validation"]
    A --> P
    P -->|Tool plan| X["LangGraph execution"]
    P -->|Local result| O2["Grounded response"]
    X --> M["Authenticated MCP server"]
    G -->|Trusted checkout| M
    E["External MCP clients"] --> M
    M --> S["Shared commerce services"]
    C --> S
    S --> D[("PostgreSQL")]
    O["Order simulator"] --> D
```

The deterministic layer was introduced to avoid needless inference for understood operations such as named restaurant menus, cart inspection, contextual quantity edits, accepted choices and trusted confirmation. Unresolved requests use compact semantic extraction rather than unrestricted model-driven commerce decisions.

The AI interprets food, quantity, total/per-item price, delivery deadlines, cuisine, diet and allergy constraints. Code checks original user evidence, merges applicable profile and cart restrictions, compiles a typed plan and resolves catalogue IDs from grounded results. The business layer re-reads authenticated profile, catalogue and cart state, enforces diet/allergen/availability/budget/ETA policies and validates checkout consent independently. Price discovery, authorization to spend and permission to place an order are separate.

### Technology stack

| Layer | Technology |
| --- | --- |
| Frontend | Next.js, React, TypeScript |
| Backend | Python 3.11, FastAPI, Pydantic |
| Data | PostgreSQL, SQLAlchemy, Alembic |
| MCP | Official Python MCP SDK, Streamable HTTP |
| Intent interpretation | LangChain Core |
| Workflow execution | LangGraph |
| Model integrations | Ollama, Groq, OpenAI, Gemini |
| Deployment | Vercel frontend, Render backend startup support, Docker Compose for local database |
| Tests | Pytest, Playwright, TypeScript tests, live MCP scripts |

See the full [ARCHITECTURE.md](ARCHITECTURE.md) for HLD, LLD, query routing, the prompt-to-policy pipeline, performance design, sequence diagrams, ER diagrams, recovery and explicit trade-offs.

## Latest RC12 evaluation

Locally recorded on **27 December 2026**, application revision `17cc948`; results documented in push `71d05af`. Model: Ollama `qwen3.6:27b`.

| Metric | Result |
| --- | ---: |
| Sample intents attempted / scored | 40 / 40 |
| Passed / failed | 34 / 6 |
| Task success | **85%** |
| Observed constraint violations | **0** |
| Average MCP tool calls | 2.5 |
| Average end-to-end intent latency | 19.59 seconds |
| Input / output tokens | 17,306 / 4,514 |
| Total tokens | 21,820 |
| External inference charges | USD 0.00 |

Local hardware, electricity and operating costs are not included in external inference charges.

Separate RC12 verification: full backend regression passed; frontend typecheck, tests and production build passed; independent public MCP guardrails **17/17**; trusted customer approval integration **5/5**; live MCP smoke discovered **11 tools**; group-order API regression tests passed.

These are project-recorded local results against the supplied dataset, not official hidden-test scores or a fresh measurement of hosted latency. See [EVALUATION.md](EVALUATION.md) for methodology, failed intent IDs, reproducibility and evidence boundaries.

## Local setup

The following commands assume a clean local development environment and the supplied challenge dataset. Keep local or test data separate from the public deployment.

### Prerequisites

- Python 3.11
- UV package manager
- Docker and Docker Compose
- Node.js 22.23.4 (see `frontend/.node-version` and package engine requirement)
- Configured and available LLM provider
- Original challenge dataset (`restaurants.json`, `dishes.json`, `intents.json`)

### 1. Clone and configure

```powershell
git clone https://github.com/srinidhi4803/twiggy-genie.git
Set-Location twiggy-genie
Copy-Item .env.example .env
```

Edit the local `.env` to match the selected provider and database. Replace the database-password template with a local secure password and make `DATABASE_URL` consistent. The Compose database binds only to loopback on the configured port.

```powershell
docker compose up -d --wait
uv sync --locked --python 3.11
uv run --locked alembic upgrade head
```

### 2. Seed the supplied catalogue

Put the original files at:

```text
data/raw/twiggy_genie_v1/
    restaurants.json
    dishes.json
    intents.json
```

```powershell
uv run --locked python -m backend.catalogue.ingestion --source data/raw/twiggy_genie_v1
```

The ingestion command consumes the supplied JSON restaurant and dish files. The evaluation runner consumes the intent JSON. The raw dataset and generated reports are intentionally excluded from the public repository.

### 3. Configure the model and trusted workflow

For the recorded RC12 local evaluation, use the following values in the backend `.env`:

```dotenv
GENIE_STRUCTURED_WORKFLOWS=true
GENIE_GOAL_COMPILER=true
GENIE_MODEL_PROVIDER=ollama
GENIE_MODEL_NAME=qwen3.6:27b
OLLAMA_BASE_URL=http://127.0.0.1:11434/v1
GENIE_MCP_URL=http://127.0.0.1:8000/mcp
```

The selected Ollama model must already be available on the configured server. Adjust the endpoint if remote on a trusted network. Both structured workflow flags are intentionally enabled; the settings class defaults them to false. For Groq, OpenAI or Gemini configure the corresponding model and server-side API credential; see `.env.example`. Provider choice can affect evaluation, and the selected provider must support the intended model schema/tool contract.

Generate a secure local encryption key:

```powershell
uv run --locked python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Set the generated value as `GENIE_CONFIRMATION_KEY` in the local `.env`; do not commit or share the key. Keep provider credentials and production secrets server-side.

### 4. Start the backend and simulator

In one terminal at the repository root:

```powershell
uv run --locked uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

In a separate terminal at the repository root:

```powershell
uv run --locked python -m backend.orders.worker
```

Local REST docs: [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

### 5. Start the frontend

In a third terminal at the repository root:

```powershell
Set-Location frontend
Copy-Item .env.example .env.local
npm ci
npm run dev
```

The frontend environment example uses:

```dotenv
BACKEND_URL=http://127.0.0.1:8000
APP_ORIGIN=http://localhost:3000
```

Open [http://localhost:3000](http://localhost:3000). Create a test account and select a supported city and profile. For deployment, the server-side gateway uses the configured public backend and correct application origin; do not expose provider keys to the browser.

## MCP integration

- **Remote endpoint:** `https://twiggy-genie-fm1c.onrender.com/mcp`
- **Local endpoint:** `http://127.0.0.1:8000/mcp`
- **Transport:** Streamable HTTP
- **Authentication:** `Authorization: Bearer TOKEN`
- Plain browser navigation to the authenticated MCP URL is not itself a successful MCP connection. Use a real MCP client / MCP Inspector.

### Automated evaluation token

`POST /api/eval/token` creates a fresh evaluation user with the supplied profile and returns an MCP bearer token.

Request body:

```json
{
  "diet": "veg",
  "allergens": ["peanut"],
  "city": "Bengaluru",
  "budget": 300
}
```

Supported diet codes: `veg`, `jain`, `eggetarian`, `nonveg`. Allergens are declared catalogue codes; budget is an integer in INR, and the city must be supported by the seeded catalogue.

Response:

```json
{"token":"<evaluation-bearer-token>"}
```

PowerShell example against the public backend (use the local base URL for local evaluation instead):

```powershell
$base = "https://twiggy-genie-fm1c.onrender.com"
$profile = @{
    diet = "veg"
    allergens = @("peanut")
    city = "Bengaluru"
    budget = 300
} | ConvertTo-Json
$response = Invoke-RestMethod -Uri "$base/api/eval/token" -Method Post -ContentType "application/json" -Body $profile
$token = $response.token
```

Configure the MCP client with `$base/mcp` and the `Authorization: Bearer <token>` header. Do not publish the returned credential. A fresh token can be issued for another independent profile. External assistants supply their own inference, and do not require our LLM credentials. This integration uses bearer credentials rather than a full OAuth discovery flow.

### Tool contract

The eight mandatory names are preserved exactly. Nine ordinary tools are exposed including cart edits, and the default configuration exposes two optional group planning tools.

| Tool | Purpose |
| --- | --- |
| `search_restaurants` | Discover eligible restaurants and dishes using typed filters |
| `get_menu` | Retrieve eligible menu items |
| `add_to_cart` | Add a verified dish after validation |
| `view_cart` | Retrieve the authenticated user's cart |
| `preview_order` | Return checkout preview and confirmation ID |
| `place_order` | Place an authorized simulated order using confirmation ID |
| `track_order` | Read owned order status and lifecycle |
| `cancel_order` | Cancel an eligible owned order |
| `update_cart` (additional) | Set quantity, remove, replace or clear |
| `plan_group_order` (optional) | Read-only manual group planning |
| `apply_group_order` (optional) | Stage exact accepted manual group plan |

Use the advertised input/output schemas returned by MCP tool discovery. For named dishes use `dish_query`, not a complete sentence; for named restaurants use `restaurant_name` or `restaurant_id`. When modifying an existing cart, carry supported restrictions using `respect_cart=true` and returned `constraints_to_carry`. A search result does not reserve cart capacity; the final combined cart is validated. No results does not authorize changing cities, dropping allergies, relaxing diet or inventing a substitute.

### Checkout sequence and safety

1. Search/menu: identify eligible real dishes; no cart mutation.
2. Add or update only with the customer's intended selection.
3. View current cart. Call `preview_order` and display actual details.
4. Obtain explicit customer confirmation, then submit the valid confirmation ID to `place_order`.
5. For totals above ₹2,000, independent trusted additional approval is required. An MCP tool alone cannot grant that approval.
6. Track the simulated order or cancel if still eligible.

Confirmation IDs expire after five minutes and bind authenticated owner, cart/profile versions and checkout snapshot. Invalid, stale, expired or unauthorized confirmations cannot create an order; valid replay cannot create a duplicate. The built-in web controller enforces conversation-based consent; an external assistant must obtain its user's approval independently. A confirmation ID is not proof of external conversational consent.

## Example workflows

Log in to a supported city/profile, then try these examples; responses depend on current catalogue, profile and cart.

| Customer message | Expected behavior |
| --- | --- |
| “Find something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian” | Resolve food and quantity, preserve profile/exclusions, filter eligible options, clarify or refuse safely if insufficient options |
| “What are available in Masala Point 100?” | Resolve catalogue restaurant name; retrieve eligible menu if available in the city |
| “Make it two” after an item is selected | Resolve the intended quantity or ask a focused question if ambiguous |
| “Swap this for something less spicy” | Find an eligible alternative, require a grounded selection and validate replacement |
| “Recommend based on my past orders” | Rank already eligible dishes using owned delivered-order history |
| “Set my order budget to 600” | Trusted cart-specific authorization, distinct from the saved profile budget and checkout consent |
| “Review checkout” followed by confirmation | Display verified snapshot, await approval and ask again if high value |
| “Track my last order” | Resolve owned order, show current simulated status |

Named restaurants and dish examples are not hardcoded availability guarantees.

## Collaborative group ordering

The **Group order** workspace offers manual planning and persistent shared group chat.

### Manual plan (web or optional MCP tools)

`plan_group_order(request)` is read-only. It considers each participant's dish/meal, quantity, diet, allergen and budget preferences, shared budget and ETA, and plans a feasible single-restaurant allocation. The strictest diet and combined allergens are applied, and the split is informational. `apply_group_order(group_plan_token)` validates the exact plan token and stages it into the organizer's empty cart. The token is user/profile/cart/catalogue-bound, expires after five minutes and cannot authorize spending or checkout.

```json
{
  "request": {
    "participants": [
      {"participant_id":"A","meal_type":"dinner","diet":"veg","allergens":["peanut"],"budget":350,"quantity":1},
      {"participant_id":"B","meal_type":"dinner","allergens":["dairy"],"spice_min":3,"budget":350,"quantity":1}
    ],
    "budget":700,
    "max_eta_minutes":40,
    "split_mode":"by_item"
  }
}
```

An infeasible or over-budget result is a read-only outcome, not permission to stage another plan silently. Optional group MCP tools are enabled by default and can be disabled using `MCP_GROUP_ORDERS_ENABLED=false`; the nine ordinary tools remain.

### Shared room (RC12)

1. Organizer creates an authenticated room, specifies the group budget and expected members, and shares the expiring invitation link.
2. Invitees sign in with their own accounts, explicitly join, set personal budgets and confirm readiness.
3. The organizer starts chat when everyone is ready; participants request catalogue-grounded suggestions and select/confirm their own items.
4. The backend validates shared restrictions, individual and group spending, membership, versioned state, single-restaurant consistency and exact integer-paise bill split.
5. Organizer stages the combined selection into an empty cart, then uses ordinary checkout preview and trusted authorization.

The organizer's saved delivery location is authoritative. Member/profile changes invalidate affected plans. Shared-room messages and selections persist; polling refreshes the workspace. The group chat is a bounded catalogue-backed workflow, not an unrestricted multi-user LLM planner. The organizer handles the simulated checkout; there are no individual payments, mailbox ownership verification or automatically sent emails.

## Testing and evaluations

Run with isolated local data and seeded catalogue. Do not run state-changing suites against a production database without an explicit isolated evaluation plan.

### Backend and frontend checks

From the repository root, with the local database running and migrations applied:

```powershell
uv run --locked ruff check backend tests scripts migrations evals
uv run --locked pytest -q -W error
uv run --locked alembic check
```

The backend CI workflow checks formatting, lint, migrations and tests on a CI PostgreSQL service.

```powershell
Set-Location frontend
npm run lint
npm run typecheck
npm run test
npm run build
Set-Location ..
```

### Live MCP and Genie smoke tests

```powershell
uv run --locked python -m scripts.mcp_live_smoke
uv run --locked python -m scripts.mcp_inspector_smoke
uv run --locked python -m scripts.genie_graph_smoke
uv run --locked python -m scripts.genie_structured_controller_smoke
uv run --locked python -m scripts.frontend_gateway_smoke
```

MCP Inspector smoke requires its configured Node/Inspector environment. Browser smoke is available via `uv run --locked python -m scripts.frontend_browser_smoke`; install supported Playwright browser dependencies and follow the script's environment requirements.

### Reproduce the original evaluation

```powershell
uv run --locked python -m evals.run
uv run --locked python -m evals.run --ids 5 6 15 20 29 34
```

The runner starts its local verification server and collects evidence, scores, latency, token and cost metrics. The second command reruns the six recorded failed intent IDs, not the complete 40-case score.

### Independent guardrails and trusted approvals

```powershell
uv run --locked python -m evals.mcp_guardrails --local --run-simulated-orders
uv run --locked python -m evals.mcp_trusted_approvals --run-simulated-orders
```

These two local modes require a loopback database; trusted approval requires a configured key. They are separate from the original intent evaluation.

The independent external contract harness supports read-only data preflight and a stateful staging test:

```powershell
uv run --locked python -m evals.mcp_external --dataset data/raw/twiggy_genie_v1
uv run --locked python -m evals.mcp_external --base-url http://127.0.0.1:8000 --dataset data/raw/twiggy_genie_v1 --run-simulated-orders --report data/generated/evaluations/mcp-external.json
```

The separate black-box external suite uses only the evaluation-token endpoint and MCP. Remote execution creates evaluation users and simulated orders on the target; use isolated staging and plan cleanup. The 15-scenario external candidate harness is not the 17-case local public MCP guardrails suite, and no official hidden-test score is claimed. Output report paths must be new files.

## Deployment and limitations

The frontend is hosted on Vercel and the supplied backend address is on Render. `scripts/render_start.sh` applies migrations, configures permitted MCP hosts, starts the persistent simulator and FastAPI. Production environment settings must include database connection, provider access, encryption key, structured workflow flags, correct origins and an available seeded catalogue. A hosted smoke test must confirm those settings, not merely a local regression pass.

Important boundaries:

- All transactions and delivery status transitions are simulated; ETA uses catalogue preparation time and distance-based travel approximation.
- Allergens are checked against supplied catalogue metadata, not real kitchen cross-contact.
- External MCP clients must represent request constraints in typed fields and obtain explicit consent. High-value and spending authorization require trusted mechanisms outside MCP-only authority.
- Missing food, incompatible restrictions, insufficient budget or ambiguous intent may safely lead to clarification, alternatives or refusal.
- Full post-RC12C multi-account browser checkout walkthrough remains to be recorded; order/group updates use polling.
- Results may vary with inference configuration, catalogue and infrastructure. Deployment verification is separate from the recorded local evaluation.
- `.env.example` and `frontend/.env.example` contain templates only. Do not commit `.env`, tokens, provider keys, generated private traces or real customer credentials. Verify the repository and its history for secrets before submission.

## AI usage log

The project owner confirms use of **ChatGPT and Codex** as AI-assisted development tools. Runtime model usage in Genie is a separate application feature.

| Tool | Scope of assistance | Review / evidence |
| --- | --- | --- |
| ChatGPT and Codex | Development and debugging assistance while building the Twiggy Genie application | AI-assisted suggestions are subject to developer review and project regression/integration validation. Tool-specific individual prompts, hours and exact code attribution are not asserted. |
| ChatGPT | Submission requirement audit, review of the RC12 source/architecture and interpretation of existing evaluation documentation; drafting and refining README, architecture diagrams and evaluation report | Source references, exact MCP names, limits, recorded RC12 numbers and known limitations are checked against the supplied code and report. The updated documents are prepared for developer review and commit. |

The reported RC12 results come from the project's executed evaluation and regression evidence, not AI-generated scores. Architectural descriptions do not claim unverified deployment behavior or hidden-test success. The project owner must review this disclosure and the final documentation before submission.
