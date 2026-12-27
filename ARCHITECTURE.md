# Twiggy Genie — System Architecture (RC12)

**Scope:** RC12 individual ordering and collaborative group ordering  
**Implementation baseline:** `17cc948` (RC12 feature implementation); `71d05af` (evaluation and architecture documentation revision).  
**Repository:** [srinidhi4803/twiggy-genie](https://github.com/srinidhi4803/twiggy-genie)  
**Web application:** [Twiggy Genie](https://twiggy-genie-6sy7.vercel.app/)  
**Public backend (project-provided):** [Twiggy Genie API](https://twiggy-genie-fm1c.onrender.com) · [Remote MCP endpoint](https://twiggy-genie-fm1c.onrender.com/mcp)  
**Related documents:** [README.md](README.md) · [EVALUATION.md](EVALUATION.md)

This document describes the implemented architecture, the reasoning behind it, and the boundaries of the system. Diagrams show logical components and important execution paths; they do not imply that every component is deployed as a separate service. Deployment settings and evaluation results are distinguished from source-code capabilities.

## Table of contents

1. [Purpose and requirements](#1-purpose-and-requirements)
2. [High-level design](#2-high-level-design)
3. [Deployment and communication](#3-deployment-and-communication)
4. [Hybrid AI architecture and query routing](#4-hybrid-ai-architecture-and-query-routing)
5. [Prompt-to-policy constraint pipeline](#5-prompt-to-policy-constraint-pipeline)
6. [LangChain, LangGraph and model providers](#6-langchain-langgraph-and-model-providers)
7. [Latency optimization and inference efficiency](#7-latency-optimization-and-inference-efficiency)
8. [Low-level design: identity and catalogue](#8-low-level-design-identity-and-catalogue)
9. [Low-level design: cart, budget and checkout](#9-low-level-design-cart-budget-and-checkout)
10. [Low-level design: orders, history and personalization](#10-low-level-design-orders-history-and-personalization)
11. [API and MCP contracts](#11-api-and-mcp-contracts)
12. [Data model and persistence](#12-data-model-and-persistence)
13. [Collaborative group ordering](#13-collaborative-group-ordering)
14. [Frontend, streaming and recovery](#14-frontend-streaming-and-recovery)
15. [Security and trust boundaries](#15-security-and-trust-boundaries)
16. [Architectural decisions and trade-offs](#16-architectural-decisions-and-trade-offs)
17. [Evaluation, traceability and limitations](#17-evaluation-traceability-and-limitations)

---

## 1. Purpose and requirements

Twiggy Genie is an AI-native food-ordering system. A customer can discover restaurants and dishes, refine a request, manage a cart, review an order, explicitly confirm it and track its simulated delivery. The same underlying commerce capabilities are exposed to external assistants through an authenticated Model Context Protocol (MCP) server. RC12 adds persistent invitation-based collaborative group ordering.

The problem is not merely to generate plausible conversational answers. A natural-language instruction such as “Order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian” describes multiple requirements, some of which must be enforced regardless of model output. The authoritative answer must come from actual catalogue and cart data.

### 1.1 Requirements

| Area | Design requirement |
| --- | --- |
| Account and identity | Signup, login, saved address/location, diet, allergens, budget and user-scoped data |
| Catalogue | Seed the supplied restaurants and dishes; filter cuisine, dish, diet, allergens, prices, ratings, ETA and restaurant availability |
| Commerce | Versioned cart, quantity changes, checkout preview, simulated order lifecycle, status and eligible cancellation |
| MCP | Remote Streamable HTTP endpoint, per-user bearer authentication, typed tool contracts, test-token endpoint |
| Agent | Multi-turn references, clarification, grounded selection, cart preview and explicit checkout consent |
| Safety | Backend enforcement of diet, allergens, budgets, delivery constraints, availability and additional approval above ₹2,000 |
| Evaluation | Reproducible end-to-end sample-intent measurements and independent MCP checks |
| Experience | Streaming chat, visible tool activity, live cart, preference-based recommendations and group ordering |

### 1.2 Non-functional priorities

- **Correctness before convenience:** a safe refusal is preferable to an invented dish, unapproved order or violated restriction.
- **Consistency:** built-in Genie and external MCP clients share commerce services and policy enforcement.
- **Efficiency:** deterministic resolutions avoid model inference where possible; compact typed semantic extraction is used for unresolved requests.
- **Recoverability:** database-backed conversation progress, request identifiers, execution leases and version fences reduce unsafe replay.
- **Privacy and isolation:** identity comes from validated credentials, not tool arguments or AI-generated content.
- **Extensibility:** model providers, intent contracts, commerce modules and group features are separated by explicit interfaces.

All transactions and order status transitions in this project are simulated. There is no real merchant integration or payment processing.

---

## 2. High-level design

Twiggy Genie is a **modular monolith**: separate logical backend modules share a PostgreSQL database and execute in a FastAPI application process; the order simulator runs as a separate worker. The Next.js web application is a separately deployed frontend. An external assistant need not call Genie's own model to use the commerce MCP tools.

### Diagram 1 — System context and container architecture

```mermaid
flowchart TB
    U["Customer"] --> WEB["Next.js web workspace"]
    A["External MCP-capable assistant"] --> MCP
    WEB --> BFF["Next.js server gateway"]
    BFF --> API
    subgraph BE["FastAPI backend"]
        API["Authenticated REST routes"]
        API --> GC["Genie conversation controller"]
        API --> CS["Shared commerce services"]
        API --> GR["Collaborative group services"]
        GC --> HY["Context resolver + semantic interpretation + compiler"]
        HY --> LG["LangGraph plan executor"]
        LG --> MC["Genie MCP client"]
        GC -->|Trusted checkout| MC
        MC --> MCP["Bearer-authenticated /mcp"]
        MCP --> CS
        MCP -->|Optional group plan tools| GP["Manual group planner"]
        GP --> CS
        GR --> CS
        CS --> POL["Shared policy validation"]
    end
    HY -. "Only if needed" .-> MODEL["Configured LLM provider"]
    GC --> DB[("PostgreSQL")]
    GR --> DB
    CS --> DB
    POL --> DB
    WORKER["Persistent order simulator"] --> DB
    API -->|SSE / JSON| BFF
    BFF --> WEB
```

### 2.1 Responsibilities and interfaces

| Component | Responsibility | Main implementation |
| --- | --- | --- |
| Browser UI | Auth screens, profile, conversation history, personal chat, live cart, order timeline, collaborative workspace | [frontend/src/components](frontend/src/components) |
| Next.js server gateway | Session cookie, backend forwarding, origin validation, allowlisted route access, stream forwarding | [frontend/src/lib/server/backend.ts](frontend/src/lib/server/backend.ts), [frontend/src/lib/server/routes.ts](frontend/src/lib/server/routes.ts) |
| FastAPI entry point | Register REST routes, MCP transport and lifecycle | [backend/main.py](backend/main.py) |
| Genie controller | Load authenticated context, route consent, invoke deterministic or semantic paths, persist responses | [backend/genie/controller.py](backend/genie/controller.py), [backend/genie/structured_controller.py](backend/genie/structured_controller.py) |
| AI workflow | Resolve intent, compile and authorize plans, execute through typed tools | [backend/genie](backend/genie) |
| MCP server | Authenticated discovery and execution of typed commerce tools | [backend/mcp](backend/mcp) |
| Commerce | Catalogue, cart, checkout, lifecycle and reusable restrictions | [backend/catalogue](backend/catalogue), [backend/cart](backend/cart), [backend/orders](backend/orders), [backend/policies](backend/policies) |
| Group services | Read-only manual planning, secure invitations, shared selections and organizer checkout | [backend/group_orders](backend/group_orders), [backend/collaborative_groups](backend/collaborative_groups) |
| Data access | SQLAlchemy models, database sessions and Alembic versioned migrations | [backend/models](backend/models), [backend/db.py](backend/db.py), [migrations](migrations) |
| Order worker | Advance due simulated transitions and persist events | [backend/orders/worker.py](backend/orders/worker.py) |

### 2.2 Technology choices

| Layer | Technology | Why |
| --- | --- | --- |
| Web | Next.js, React, TypeScript | Interactive workspace and server-side session gateway in the same application |
| Backend | Python 3.11, FastAPI, Pydantic | Typed validation, asynchronous model/MCP integrations and explicit API contracts |
| Database | PostgreSQL, SQLAlchemy, Alembic | Transactional commerce integrity, foreign keys, locking, migrations |
| Remote tools | Python MCP SDK, Streamable HTTP | Standardized tool discovery and execution for internal and external assistants |
| Semantic processing | LangChain Core | Provider-agnostic prompt composition and structured interpretation |
| Execution | LangGraph | Conditional prepare/execute orchestration with resumable application state |
| Inference | Ollama, Groq, OpenAI, Gemini integrations | Configurable inference without coupling commerce to a particular model |
| Infrastructure | Docker Compose for local PostgreSQL; UV and lockfiles; hosted startup script | Reproducible dependencies and explicit service lifecycle |
| Testing | Pytest, script-based live MCP checks, TypeScript tests, Playwright | Regression, contract, integration and browser verification |

---

## 3. Deployment and communication

The supplied public frontend is hosted on Vercel and the project owner identifies the backend as `https://twiggy-genie-fm1c.onrender.com`. The remote MCP URL is `https://twiggy-genie-fm1c.onrender.com/mcp`. The repository includes a Render-compatible backend startup script. Service health, database readiness, hosted model, environment settings and deployed commit should be independently checked; local evaluation results do not establish hosted parity.

### Diagram 2 — Deployment topology

```mermaid
flowchart LR
    BR["Customer browser"] -->|HTTPS| VF["Vercel: Next.js"]
    VF -->|HTTPS REST + streamed events| API
    EXT["External MCP client"] -->|HTTPS /mcp + Bearer| API
    subgraph Host["Backend host — Render startup supported"]
        API["FastAPI / Uvicorn"]
        API -->|Internal HTTP /mcp| API
        W["Order simulator worker"]
        START["Startup script"] -->|Apply Alembic migrations| PG
        START --> API
        START --> W
    end
    API -->|SQLAlchemy| PG[("PostgreSQL")]
    W --> PG
    API -->|Configured inference API| LLM["Groq / Gemini / OpenAI / Ollama"]
```

`scripts/render_start.sh` validates required environment variables, builds MCP host allowlists for local and external requests, applies migrations, starts the simulator and Uvicorn, and stops remaining processes if a required service exits. Local setup uses `compose.yaml` for PostgreSQL, `uv sync --locked`, migrations, dataset ingestion and a separate frontend process. Catalogue ingestion remains a deliberate setup operation, not an implicit part of backend startup.

### 3.1 Configuration boundaries

| Configuration | Role |
| --- | --- |
| `BACKEND_URL`, `APP_ORIGIN` | Server-side frontend forwarding and expected application origin |
| `DATABASE_URL` | PostgreSQL connection; server only |
| `GENIE_MCP_URL` | Internal MCP client endpoint |
| `MCP_ALLOWED_HOSTS`, `MCP_ALLOWED_ORIGINS` | MCP transport host/origin validation |
| `GENIE_STRUCTURED_WORKFLOWS`, `GENIE_GOAL_COMPILER` | Select the structured RC12 execution and semantic-goal compiler paths; both are enabled in the documented evaluation setup |
| `GENIE_MODEL_PROVIDER`, `GENIE_MODEL_NAME` | Inference provider and model; not an authority for business operations |
| Provider credentials, `GENIE_CONFIRMATION_KEY` | Server-side secrets; the latter encrypts retained checkout credentials and supports opaque approval data |
| `MCP_GROUP_ORDERS_ENABLED` | Optional manual group planning tools; enabled by default |

The configuration class defaults the two structured workflow flags to false; deployment must explicitly enable them to obtain the documented structured RC12 behavior. Environment examples are safe templates, not production credentials.

### 3.2 Transports

| Interface | Transport | Used for |
| --- | --- | --- |
| Browser → Next.js → FastAPI | HTTPS/JSON | Session, profile, conversation submission, cart, order and group APIs |
| Genie → MCP | Streamable HTTP, bearer credential | Internal commerce tool discovery and execution |
| External assistants → MCP | Streamable HTTP, bearer credential | Standard MCP commerce integration |
| FastAPI → browser via gateway | SSE | Durable personal chat turn events and tool results |
| Browser → order/group APIs | Periodic polling | Order detail and group room/chat refresh; not dedicated WebSocket or pushed chat order notifications |
| Backend → PostgreSQL | SQLAlchemy | Transactions, state, journal and catalogue |
| Backend → inference provider | Provider-specific API | Structured semantic response or optional bounded model/tool loop |

---

## 4. Hybrid AI architecture and query routing

### 4.1 Design principle

A single natural-language request can be a read, a mutation, a continuation, a clarification, a consent decision or an unsupported request. Sending everything to an unrestricted tool-calling model introduces unnecessary latency and risk. Genie instead routes based on trusted conversation state and recognized user intent, using a model only when deterministic interpretation is insufficient.

The normal RC12 configuration enables the structured workflow and goal compiler. The alternate structured-plan interpreter and bounded model/tool loop are retained for configuration-dependent compatibility; they are not the main evaluated RC12 path.

### Diagram 3 — End-to-end request router

```mermaid
flowchart TD
    U["New personal chat turn"] --> AUTH["Authenticate, claim turn, load context"]
    AUTH --> C{"Trusted consent or immediate result?"}
    C -->|Authorized| CHECK["Trusted checkout execution"]
    C -->|Decline / expired / second consent / clarification| RESP
    C -->|No| PRE{"Explicit preview action?"}
    PRE -->|Yes| PV["preview_order"]
    PRE -->|No| MODE{"Structured workflows enabled?"}
    MODE -->|No| LOOP["Bounded model-tool loop; placement excluded"]
    MODE -->|Yes| P["Resolve pending cart change / budget quote / allergy slot"]
    P --> R{"Immediate result or blocked prior execution?"}
    R -->|Yes| RESP["Grounded response, persist turn"]
    R -->|No| RES["Deterministic intent resolver"]
    RES --> D{"Recognized route?"}
    D -->|Contextual plan / choice / swap| PLAN["Prepare validated plan or local result"]
    D -->|Consent without valid preview| RESP
    D -->|Semantic required| FAST{"Goal compiler enabled and deterministic fast path?"}
    FAST -->|Named restaurant / price discovery| PLAN
    FAST -->|No| SEM["LangChain semantic extraction"]
    SEM --> COMP["Compile / authorize against original request"]
    COMP -->|Invalid / unresolved| RESP
    COMP -->|Valid| PLAN
    PLAN -->|Local help / preferences / history / clarification| RESP
    PLAN -->|Tool workflow| LG["LangGraph prepare / execute"]
    CHECK --> MCP["Authenticated MCP tools"]
    PV --> MCP
    LOOP --> MCP
    LG --> MCP
    MCP --> BUS["Shared commerce services and policy checks"]
    BUS --> RESP
```

The diagram summarizes the control hierarchy, not every branch. A turn can finish before a model or MCP tool is invoked; establishing an MCP connection/listing tools is not equivalent to executing a commerce tool. Pending quote acceptance may resume a previously validated plan directly. Recovery-required operations are not automatically repeated.

### 4.2 Routing matrix

Examples illustrate the supported intent categories. Exact behavior also depends on current cart, profile, catalogue, authorization and feature flags.

| Input / situation | Resolution | Representative action/result |
| --- | --- | --- |
| “Show my cart” | Recognized read-only request | `cart.view` → `view_cart` |
| “Make it two” | Contextual quantity resolution; clarify if multiple possible targets | `cart.set_quantity` / `update_cart`, or trusted cart-change workflow |
| “Remove the first item”; “clear my cart” | Resolve current item and explicit mutation | `update_cart`; trusted controls may handle the change |
| “Add the second one” after recommendations | Validate stored offered option, cart version and selection expiry | `cart.add` → `add_to_cart` |
| Relative swap for less-spicy food | Resolve cart item and search for a suitable replacement; no silent substitution | Relative-swap plan, eligible alternatives and validated replacement |
| “What are available in Masala Point 100?” | Named restaurant lookup by exact/partial match; clarify multiple matches | `get_menu`; no model inference on recognized menu requests |
| “Find something for exactly ₹600” | Grounded generic monetary discovery where recognized | Search using total price bounds; no automatic spending approval |
| “Recommend based on my past orders” | Explicit personalized discovery | History-ranked eligible results |
| “Find a vegetarian spicy meal without peanuts in 30 minutes” | Deterministic where supported or semantic goal extraction | Search with diet, exclusions, spice, ETA and profile budget |
| Ordering instruction with quantity and restrictions | Distinguish recommendation from order preparation; compile dependent steps | Discover → grounded selection → add → preview (not placement) |
| “Something nice” | Guided discovery or focused clarification based on available context | Never invent a preference or commit an order |
| “My allergens” with saved exclusions | Resolve from profile/context, no repeated question | Carry known excluded allergens into food request |
| “My allergens” with no known exclusions | Persist missing-allergen clarification and original request | Resume only with a valid answer/current cart; no mutation before clarification |
| “Set my order budget to 600” | Recognized explicit budget command | Trusted temporary cart-budget authorization, not profile edit or checkout |
| “Yes” after price/budget quote | Context-specific authorization | Approve quoted budget if still valid, resume quoted plan |
| “Yes” after valid checkout preview | Trusted consent evaluation | Authorize ordinary checkout or ask distinct high-value confirmation |
| “Yes” without a relevant pending interaction | Not authorization | Clarification or contextual acknowledgement |
| “Track my last order” | Resolve latest owned order | `track_order`; ask if ambiguity requires selection |
| Explicit cancellation | Resolve ownership and independently check cancellation authority | `cancel_order`, subject to current status |
| General knowledge unrelated to food ordering | Scope handling | Local help/out-of-scope response |
| Group chat request | Separate authenticated collaborative API | Bounded catalogue suggestions, not the personal LLM workflow |

Important routing source files: [intent_resolver.py](backend/genie/intent_resolver.py), [structured_controller.py](backend/genie/structured_controller.py), [menu_workflows.py](backend/genie/menu_workflows.py), [chat_cart_changes.py](backend/genie/chat_cart_changes.py), [order_workflows.py](backend/genie/order_workflows.py), [response_signals.py](backend/genie/response_signals.py).

### 4.3 What “context” means

The context is authenticated application state, not simply text appended indefinitely to a prompt. It includes the conversation ID, recent completed turns, current cart snapshot and version, prior candidates, selected entities, delivery constraints, pending interaction, plan progress and last order reference. The controller prioritizes unresolved checkout and budget state and distinguishes an affirmative reply for one interaction from approval of another.

Pending options and allergen clarification have an expiry and version check. A new request can supersede a pending choice; an unresolved side effect instead requires reconciliation. Restaurant/dish/order IDs used for execution must resolve to matching catalogue or owned-state evidence.

---

## 5. Prompt-to-policy constraint pipeline

This section captures the main architectural decision: **interpretation is not authorization**. The prompt expresses preferences and requirements; typed plans and trusted request evidence preserve them; independently authenticated commerce services decide whether execution is legal.

### Diagram 4 — Constraint propagation and control boundary

```mermaid
flowchart TB
    M["Original message"] --> PARSE["Independent request parsing / normalization"]
    PROF["Authenticated saved profile"] --> CTX["Effective conversational context"]
    CART["Current cart, restrictions, version"] --> CTX
    HIS["Bounded recent conversation"] --> CTX
    M --> ROUTE["Deterministic resolver or semantic goal extraction"]
    CTX --> ROUTE
    ROUTE --> G["Typed goal / plan"]
    PARSE --> AUTH["Intent compiler + authority"]
    G --> AUTH
    CTX --> AUTH
    AUTH -->|Validated| F["SearchFilters / CartConstraints / action plan"]
    AUTH -->|Ambiguous / unsafe| ASK["Clarify or refuse"]
    F --> DISC["Catalogue: hard filters before ranking"]
    DISC --> EVID["Eligible IDs + grounded price/ETA + constraints_to_carry"]
    EVID --> SEL["Selection / dependent cart action"]
    F --> SEL
    SEL --> MUT["Cart service: re-read catalogue + profile; validate all lines"]
    PROF --> MUT
    MUT -->|Valid| SNAP["Cart snapshot"]
    MUT -->|Blocked| ASK
    SNAP --> PRE["Checkout: revalidate snapshot + consent"]
    PRE -->|Trusted approval only| ORDER["Order transaction"]
    PRE -->|Stale / changed / missing approval| ASK
```

### 5.1 What is sent to the model?

The controller builds a compact, redacted structured request:

- **Profile:** saved city, diet, allergen codes and default budget in INR.
- **Conversation:** recent completed turn excerpts (the controller reads at most five recent turns, with user/assistant lengths capped) and current conversation context.
- **Current request:** user-authored text, with sensitive values redacted.
- **Structured semantic request:** current constraints, bounded cart items (ID, name, quantity), offered options and pending question.
- **Privacy:** saved delivery street address is omitted from textual history/request where matched; known sensitive fields and bearer text are redacted. Model-safe payloads omit address and coordinate fields. Exact delivery coordinates remain available to the business layer for ETA.

For the goal compiler, the LangChain system prompt describes the schema and asks for *customer goals and parameters only*. It directs the model to distinguish food discovery, adding food, preparing an order, checkout preview, order management, preference/help and clarification. Unknown scalars remain null and unknown allergen lists remain empty. It explicitly specifies that all user exclusions, quantity, total budget, per-item limit and delivery deadline should be extracted, and that saved restrictions should not be requested again. Price-comparison phrases should not be included as dish names. The model never has authority to place an order.

Source: [controller.py](backend/genie/controller.py), [semantic_intent.py](backend/genie/semantic_intent.py), [semantic_interpreter.py](backend/genie/semantic_interpreter.py), [privacy.py](backend/genie/privacy.py).

### 5.2 Independent interpretation of the original prompt

A model may omit a number, confuse a price with a portion count, convert “under” to “exactly”, misunderstand a negative instruction, or fabricate a specific dish. The deterministic compiler and authority checks compensate for these failure modes.

| User evidence | Processing in RC12 | Business-layer relationship |
| --- | --- | --- |
| Food name, cuisine, restaurant | Normalize food query, distinguish generic modifiers and meal-category terms; check model-proposed names against original wording | Catalogue search/menu uses actual matching restaurant/dish IDs |
| Meal category | Detect supported categories; reject contradictory/ambiguous categories | Category-aware catalogue filtering |
| Diet | Normalize diet terms, examine negation, intersect/strengthen with saved and conversation diet | Allowed veg types; Jain-friendly flag enforced separately |
| Allergens | Recognize supported allergen vocabulary and synonyms; independently extract explicit exclusions, expand personal references | Union saved/request/cart exclusions; reject unsupported coverage; exclude dish-allergen links |
| Quantity | Independently parse portions/servings and numbers; separate price expressions from quantity; reject contradictions | Search price for requested quantity; cart quantities and combined totals checked |
| Total budget | Parse explicit monetary cap and distinguish quantity; merge with current restriction unless a trusted authorization changes it | Effective authorized budget and total cart cost enforcement |
| Unit price and monetary comparison | Parse per-item limits and strict/inclusive comparisons, exact/range/approximate amounts in integer paise | SQL checks unit price or line-total price for requested quantity |
| ETA | Derive requested deadline from original text, independently of quantity/price | Compute prep + travel and compare to effective deadline |
| Rating | Parse explicit numeric floor separately from money and time | Restaurant rating filter; separate dish rating available on MCP search |
| Spice | Ground recognized preference in original text; compile bounded spice range | Dish spice-level search filter; relative swap uses catalogue alternatives |
| Negation, condition and delegation | Check mutation commands against original text; reject unsafe conditional/negated mutations; distinguish automatic selection from user choice | Do not mutate from read-only discovery; require grounded selection and trusted checkout |
| “My allergies” / short reply | Use profile/context; if unknown, store original request and ask targeted question; validate expiry/cart version before resuming | Exclusions remain enforced, and a slot answer does not authorize unrelated spending |

In the semantic authority path, protected requirements are merged with current constraints. Model numeric proposals are checked and reconstructed from trusted request evidence; dietary/allergen restrictions can be further tightened. An unsupported intent or ungrounded mutation produces a clarification rather than arbitrary execution. `IntentPlan` validates steps, supported action fields and dependencies; the driver consumes verified earlier step results instead of accepting invented resource IDs.

The explicit generic discovery path can also normalize price/rating/category requests without an inference call. MCP query normalization supports generic spice and meal patterns separately from Genie's semantic compiler. These pathways need not use identical internal thresholds for every phrase; they converge on typed filter fields and common commerce policy. For example, MCP generic “spicy” guidance uses level 4 (very spicy 5), while the goal compiler's recognized semantic spicy preference can set a minimum of 3.

Sources: [intent_compiler.py](backend/genie/intent_compiler.py), [intent_authority.py](backend/genie/intent_authority.py), [price_constraints.py](backend/genie/price_constraints.py), [input_normalization.py](backend/input_normalization.py), [allergy_context.py](backend/genie/allergy_context.py), [query_normalization.py](backend/catalogue/query_normalization.py), [plan_actions.py](backend/genie/plan_actions.py).

### 5.3 Hard policy versus discovery preferences

| Layer | What persists / is enforced |
| --- | --- |
| Profile | City/location, diet, allergen exclusions and default budget |
| Conversation and intent | Task-specific evidence, food/cuisine/restaurant, rating, spice, quantity, monetary comparisons, dietary/allergen/budget/ETA restrictions |
| Search filter | All eligible candidates satisfy applicable hard restrictions plus the supplied catalogue filter fields before ranking. Price comparisons consider requested quantity. |
| Cart constraints | Diet, allergens, budget and max ETA are carried into mutations and stored in the cart as applicable; quantity/source dish are independently checked |
| Checkout snapshot | Current cart and profile versions, restrictions, exact items, prices, address/location, ETA and total are locked and revalidated |

Not every discovery preference is a persisted cart invariant: specific cuisine, rating, spice and exact price comparisons are search/selection constraints, while the cart's durable `CartConstraints` contract contains diet, allergen exclusions, budget and max ETA. Genie propagates search requirements to dependent actions and their grounded selections. The backend does not falsely claim that arbitrary external clients' natural-language-only preferences become persistent cart constraints unless the client represents them through supported fields. For external MCP use, `respect_cart=true` and `constraints_to_carry` preserve supported cart restrictions across searches and mutations.

### 5.4 Money: three meanings, three enforcement paths

A price filter is not a budget increase, and a budget increase is not consent to order.

- **Discovery comparison:** "exactly ₹200", "between ₹150 and ₹250", "around ₹200", "more than ₹200", "under ₹200", and "under ₹100 each". `price_comparisons` works in integer paise, requires currency evidence, uses inclusive ranges, adjusts strict inequalities by one paise, and defines approximate prices as ±10%. It is independent from authorization.
- **Spending ceiling:** default profile budget, possibly tightened by current request and retained cart restrictions. Search tests `unit_price × quantity`; aggregate cart cost is checked rather than just each dish.
- **Trusted budget authorization:** a direct explicit order-budget command, supported explicit higher cap in a genuine order-preparation request, or acceptance of a valid catalogue/cart quotation may change that cart's authorized budget without modifying the saved default. The model cannot grant spending authority. A quote probes actual eligible prices without changing the normal policy or cart; diet/allergens/ETA remain applied. Quote acceptance validates source request, cart/profile version, expiry and the intended dish/operation. A resumed allergy-slot response alone does not authorize a new budget increase.
- **Checkout consent:** requires a current preview and separate trusted acceptance. Totals strictly above ₹2,000 require an additional distinct approval regardless of the user's authorized budget.

### 5.5 Policy formulas and examples

Prices are stored/calculated in integer paise (100 paise = ₹1). Public budget inputs are INR; response fields with `_paise` are paise.

For normal non-quote operations:

```text
authorized_budget = current valid cart-specific approval OR saved profile budget
effective_budget = min(authorized_budget, applicable requested/cart cap)
allowed_food_types = intersection(profile diet, requested diet)
excluded_allergens = union(profile exclusions, requested exclusions, retained cart exclusions)
effective_deadline = minimum of applicable requested and retained deadlines
line_total = catalogue unit price × quantity
cart_total = sum(line_total for all cart lines)
```

Jain also requires the Jain-friendly flag. Diet compatibility: nonveg allows veg/egg/nonveg; eggetarian allows veg/egg; veg allows veg; Jain allows veg with Jain compatibility. Exclusions that the catalogue cannot support are rejected rather than assumed safe.

**Illustrative request:** “Find two vegetarian dinners under ₹300, no peanuts, delivery within 30 minutes.”

| Requirement | Resulting enforcement |
| --- | --- |
| Two portions | Requested quantity = 2; search must consider total price for two |
| Vegetarian | Intersect with profile diet; an existing Jain profile remains Jain |
| No peanuts | Union normalized peanut exclusion with all saved/pending exclusions |
| Under ₹300 | Explicit strict total comparison, plus applicable authorized spending cap |
| Within 30 minutes | ETA filter and subsequent cart ETA validation |
| Dinner | Meal-category filtering where recognized |
| “Find” | Read-only discovery; not authorization to add or order |

An eligible ₹140-per-portion dish would have an illustrative requested line total of ₹280. A ₹180-per-portion dish would not satisfy the ₹300 total comparison for two. Even the ₹280 line is not automatically acceptable if an existing cart causes the combined total to exceed its authorized budget. Prices in this example are hypothetical, not catalogue or evaluation results.

### 5.6 Constraint hand-off: worked request-to-tool example

Consider the brief's example: **“Order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian.”** Assume a vegetarian user whose saved budget is ₹500 and whose saved allergen exclusion is dairy. The following is an illustrative successful interpretation, not a recorded inference trace or a claim that a matching dish exists.

| Stage | Trusted or typed representation |
| --- | --- |
| Profile load | City from authenticated profile; diet veg; dairy excluded; ₹500 default budget |
| Semantic interpretation (if required) | Order-preparation goal, unspecified dish, one portion unless clarified, spicy preference, explicit veg and peanut exclusion, delivery deadline |
| Independent request authority | Check that “order” permits preparation, extract peanut from original request, retain dairy, verify quantity, price and 30-minute ETA; price comparison is strictly below ₹300 |
| Plan compilation | A discover step, a dependent add step referencing a verified discovery result, and a checkout-preview step only when preparation is authorized |
| Selection | A valid candidate may be selected according to the current selection policy, otherwise pause for customer choice; no made-up dish ID |

A representative *subset* of normalized search arguments in the semantic-goal path is:

```json
{
  "query": null,
  "diet": "veg",
  "allergens": ["dairy", "peanut"],
  "budget": 300,
  "max_total_paise": 29999,
  "max_eta_minutes": 30,
  "spice_min": 3,
  "quantity": 1
}
```

This illustrates the canonical typed fields after suitable parsing and authority checks; an actual execution may take a different deterministic route, include other search fields, or stop for clarification. The strict price comparison is a discovery bound, not an authorization to increase the profile budget. The semantic compiler's spice level is shown here; generic MCP discovery has its own documented spice normalization.

On the dependent cart mutation, the driver uses the corresponding verified dish identifier from the actual search result and carries the durable restrictions (diet, allergen codes, budget and max ETA). The cart uses real database prices and computes the combined cost, rejects incompatible or cross-restaurant items and independently recalculates delivery ETA. If a preview is generated, it contains the real cart and its snapshot-bound confirmation ID; the customer must then explicitly approve checkout. A search result alone is neither a cart commitment nor an order.

**If there is no eligible match:** the system can ask a targeted question, return safe alternatives consistent with protected restrictions, or produce a price-grounded quotation where that workflow applies. It must not silently drop an allergen, relax the user's diet, invent a dish, authorize spending or place an order. Independent user approval is needed for an actual increase; a quote is not a mutation.

**Known boundary:** allergen safety relies on the supplied catalogue's declared allergen coverage, not real-world kitchen practices or cross-contamination data.

---

## 6. LangChain, LangGraph and model providers

### 6.1 LangChain: semantic interpretation, not execution authority

`semantic_intent.py` defines a Pydantic `SemanticIntent` containing one to six `SemanticGoal` objects (food, limits, target, selection and clarification parameters). `ChatPromptTemplate` combines instructions and structured request JSON; `RunnableLambda` invokes the configured provider session. Supported structured providers use JSON-schema response formatting; other paths use the provider-compatible `submit_customer_intent` tool contract. Strict schema conversion supports selected Groq GPT OSS models. Provider results are validated as `SemanticIntent`; malformed/unavailable results produce a controlled model error.

The alternative structured interpreter `semantic_interpreter.py` uses a compact `submit_intent` action-plan schema and the same independent authority checks. Neither mode introduces a tool for model-authorized placement. With structured workflows disabled, `agent_loop.py` invokes a bounded model/tool loop with explicit tool validation and clarification capability; `place_order` is excluded from the model-facing tool set.

### 6.2 LangGraph: deterministic workflow execution

Actual graph implementation: [backend/genie/plan_graph.py](backend/genie/plan_graph.py). The graph has two primary nodes, **prepare** and **execute**, with conditional edges from START and between the nodes. It operates on `WorkflowState { execution, prepared, results }`; it is not a graph containing one distinct node per MCP tool.

### Diagram 5 — Actual LangGraph execution topology

```mermaid
flowchart TD
    S([START]) --> Q{"execution.status == READY?"}
    Q -->|No| Z([END])
    Q -->|Yes| P["prepare: driver.prepare"]
    P --> W{"Prepared call?"}
    W -->|No: pending or rejected| Z
    W -->|Yes| E["execute: mark RUNNING and persist"]
    E --> T["Execute typed tool and record outcome"]
    T --> R["Persist receipt, pending interaction or failure"]
    R --> Q
```

- `IntentPlan`: up to 12 ordered steps, typed actions and dependencies. Plans are checked for supported actions before partial execution begins.
- `IntentExecution`: plan ID, receipts/cursor, selected entity, required cart version, pending interaction and failure code.
- `prepare`: resolve references, merge constraints, validate selection and version, compile a tool call, or return a pending/rejected step.
- `execute`: persist RUNNING before invoking a side effect, execute via `GenieToolExecutor`, record actual result, reconcile discovery and selection decisions, persist progress.
- `READY`: next step can proceed; `WAITING_FOR_INPUT` pauses; `REPLAN_REQUIRED` requires a revised context/plan; `COMPLETED`, `FAILED`, and `RECONCILIATION_REQUIRED` stop the current execution. Stale plans may be abandoned.
- Persistence lives in application-owned PostgreSQL state and the event journal, not a separate LangGraph checkpoint database. The graph is invoked with a recursion limit and LangSmith tracing disabled for this workflow.

### 6.3 Model abstraction

[providers/factory.py](backend/genie/providers/factory.py) selects provider-specific sessions behind a common model-session interface. Ollama uses a local OpenAI-compatible endpoint; a hosted OpenAI key is never forwarded to that endpoint. Groq and OpenAI-compatible hosted sessions use server-side credentials; Gemini uses its own adapter. Selected Groq models and Ollama support the explicit structured option in code; unsupported model options fail safely. Provider timeouts and malformed responses are not treated as successful operations. Changing the model is a configuration change only if it meets the chosen response-schema/tool-call contract; live retesting remains necessary.

---

## 7. Latency optimization and inference efficiency

### 7.1 Why the deterministic layer exists

Food ordering contains many requests whose meaning is already established by a current authenticated cart, a verified catalogue, a previously offered choice or an outstanding consent decision. Routing every such message to an LLM would require transmitting context, performing inference, interpreting generated tool arguments and potentially repeating the reasoning after each tool response. It would add avoidable model latency, token consumption and dependency on provider availability. Worse, letting model output control an operation that is already well-defined would introduce ambiguity into business-critical actions.

The RC12 design instead uses **deterministic-first routing**: resolve supported commands and state transitions in application code, call the model for unresolved language interpretation, compile the result into a validated plan, and execute the plan through the same authenticated MCP/business interfaces. The deterministic resolver is a performance optimization *and* an authority boundary. It does not weaken policy, skip required user consent or bypass ownership checks to become faster.

### 7.2 Execution paths and avoided work

| Request type | RC12 execution approach | Inference efficiency |
| --- | --- | --- |
| “Show my cart” / recognized cart edit | Deterministic action and current cart context | No LLM interpretation when the command is resolved |
| “Make it two,” “add the second one,” relative replacement | Contextual quantity, candidate and cart-version resolution; ask if ambiguous | Avoid repeated interpretation of known references where supported |
| Named restaurant/menu request | Exact or partial catalogue-name resolution and typed menu action | Recognized menu lookup can complete without model inference |
| Supported generic price discovery | Independently parse monetary comparisons and compile search filters | Avoid model calls for the supported deterministic fast path |
| Pending allergy clarification, budget quote or offered choice | Resume validated state, preserve constraints and verify freshness | Avoid reconstructing the original request when the continuation is recognized |
| Explicit checkout preview / confirmation / second high-value approval | Trusted controller and confirmation state | No model is required to authorize a recognized checkout action; placement remains inaccessible to the model |
| Profile/help or supported order-history read | Resolve using trusted application state | Local results avoid model inference; not every read requires an MCP tool |
| Unresolved natural-language goal or complex discovery | Compact LangChain semantic goal extraction, then deterministic compiler/authority and LangGraph | Model performs interpretation rather than acting as an unrestricted multi-step decision maker |

The exact path depends on current state, supported phrasing, available catalogue data and configured flags. A deterministic path can still need database reads, transactions, MCP initialization or tool calls; *zero inference* is not synonymous with zero backend latency or zero tool calls.

### 7.3 Implemented performance mechanisms

| Mechanism | Implementation and reason for latency/efficiency |
| --- | --- |
| Early context-aware routing | [controller.py](backend/genie/controller.py), [structured_controller.py](backend/genie/structured_controller.py) and [intent_resolver.py](backend/genie/intent_resolver.py) prioritise known consent, pending interaction and recognized command paths before semantic fallback. |
| Named-menu and price fast paths | [menu_workflows.py](backend/genie/menu_workflows.py) resolves real restaurant names; [intent_compiler.py](backend/genie/intent_compiler.py) handles supported generic price discovery. No inference is needed if these paths resolve the request. |
| Compact prompt construction | [controller.py](backend/genie/controller.py) selects recent completed turns with length limits, current state, profile and bounded candidate IDs. [semantic_intent.py](backend/genie/semantic_intent.py) requests typed goals rather than arbitrary prose and a lengthy execution trace. Smaller relevant context is designed to constrain unnecessary token use. |
| Typed semantic extraction followed by code | [intent_compiler.py](backend/genie/intent_compiler.py) and [intent_authority.py](backend/genie/intent_authority.py) reconstruct validated plans and numerical constraints from the original request. Routine execution steps do not each require a new model decision. |
| Bounded, dependent workflow execution | [plan_graph.py](backend/genie/plan_graph.py), [plan_actions.py](backend/genie/plan_actions.py) and [plan_state.py](backend/genie/plan_state.py) prepare and execute typed actions, record receipts, and pause for missing information instead of blindly continuing. The optional alternate agent loop is bounded separately. |
| Hard filtering before ranking | [catalogue/search.py](backend/catalogue/search.py) filters city, availability, diet, allergies, quantity-adjusted budget and applicable attributes in SQL before recommendation ranking. This narrows the candidates evaluated without relaxing the business rules. |
| Trusted continuation and authorization | [chat_cart_changes.py](backend/genie/chat_cart_changes.py), [budget_quotes.py](backend/genie/budget_quotes.py), [budget_workflows.py](backend/genie/budget_workflows.py) and [consent.py](backend/genie/consent.py) preserve versioned state, verify affirmative replies against the pending interaction and use explicit authority. |
| Durable event replay and uncertain-operation recovery | [genie/router.py](backend/genie/router.py), [state.py](backend/genie/state.py) and [recovery.py](backend/genie/recovery.py) replay saved events instead of re-executing a completed operation when the browser reconnects. Uncertain side effects are reconciled, not automatically retried. |
| Streaming visible execution progress | [frontend/src/lib/genie-stream.ts](frontend/src/lib/genie-stream.ts) consumes durable SSE tool and response events. The customer can see progress during execution; this improves feedback and perceived responsiveness but does not by itself reduce measured compute time. |

No additional response cache, speculative execution, unverified parallel tool execution or model quantization speedup is claimed. The source-backed efficiencies here are chiefly avoiding unnecessary language-model invocation, using bounded context, applying selective filtering, and executing already-understood actions directly while retaining transactional and consent checks.

### 7.4 Final RC12 measured performance

The latest documented evaluation corresponds to application revision `17cc948` and the final documentation push `71d05af`, using local Ollama `qwen3.6:27b` on 27 December 2026.

| Performance indicator | RC12 result |
| --- | ---: |
| Original supplied intents attempted and scored | 40 |
| Task success | 34/40 (85%) |
| Observed constraint violations | 0 |
| Average end-to-end intent latency | **19.59 seconds** |
| Average MCP tool calls per scored intent | **2.5** |
| Input tokens across evaluation | 17,306 |
| Output tokens across evaluation | 4,514 |
| Total measured tokens across evaluation | 21,820 |
| External inference charges | USD 0.00 (local inference; hardware, power and operating costs excluded) |

The evaluation runner uses a wall-clock timer around each complete intent's evaluation and scoring, including any associated turns; this is not isolated token-generation time or a per-request SLA. It reports the mean across evaluated cases. The aggregate result includes deterministic and model-assisted paths and the MCP and persistence overhead associated with the actual workflows.

The documented run does not provide a separately measured latency distribution for deterministic versus semantic requests, their routing proportions, inference-only latency, percentiles or a controlled ablation of the deterministic layer. Accordingly, the architecture explains why these mechanisms are expected to remove unnecessary work without attributing a fabricated speedup to any one mechanism. Reproduce the run with [evals/run.py](evals/run.py) and the supplied evaluation dataset; see [EVALUATION.md](EVALUATION.md) for the recorded evidence.

---

## 8. Low-level design: identity and catalogue

### 8.1 Authentication and authorization

| Element | Implementation |
| --- | --- |
| Signup/login | Email and password validation; unique normalized email; Argon2 password hashing and rehash support |
| Identity | UUID user ID, profile version, private account state |
| Profile | Saved city, address/location coordinates, diet, excluded allergens, default budget |
| Access token | Random URL-safe 32-byte token; digest stored using SHA-256; active, expiry, revocation and audience checked |
| Audiences | API credential (8 hours) versus MCP credential (2 hours); not interchangeable |
| Test token | `POST /api/eval/token` creates fresh evaluation identity with provided diet, allergens, city, budget; city-center evaluation location; returns MCP token |
| MCP identity | Authenticate every exchange before SDK dispatch; request-local principal; service user ID supplied from principal |
| Internal Genie MCP | Issue turn-scoped MCP token for authenticated user, discover required tools; revoke token when connection exits |

### Diagram 6 — Credential and MCP execution sequence

```mermaid
sequenceDiagram
    participant C as Customer / external client
    participant R as Auth REST API
    participant DB as PostgreSQL
    participant M as MCP bearer gateway
    participant SDK as MCP SDK
    participant S as Commerce service
    C->>R: Login or POST /api/eval/token
    R->>DB: Validate account / create fresh evaluation profile
    R->>DB: Store digest, audience, expiry
    R-->>C: Appropriate credential (eval returns MCP token)
    Note over C,R: Ordinary API login can request a separate MCP token
    C->>M: MCP initialize / list / call, Bearer MCP token
    M->>DB: Validate digest, MCP audience, active/expiry/revocation
    alt Invalid credential
        M-->>C: 401
    else Authenticated
        M->>SDK: Request with trusted principal
        SDK->>S: Typed arguments + principal user ID
        S->>DB: Transaction scoped to user and policy
        DB-->>S: Actual persisted result
        S-->>SDK: Typed result
        SDK-->>M: Protocol response
        M-->>C: Structured tool output
    end
```

Sources: [auth/router.py](backend/auth/router.py), [auth/service.py](backend/auth/service.py), [auth/security.py](backend/auth/security.py), [mcp/auth.py](backend/mcp/auth.py), [genie/mcp_client.py](backend/genie/mcp_client.py).

### 8.2 Dataset and ingestion

The challenge supplies 120 restaurants and 3,000 dishes across its catalogue. The implemented loader reads the supplied `restaurants.json` and `dishes.json` files, validates typed records and catalogue relationships, normalizes allergens, upserts database rows and maintains dish-allergen links transactionally. The raw dataset and generated evaluation evidence are ignored by Git. CSV may be supplied by the challenge, but the repository's seeding path uses JSON. The dataset is required for reproducible live evaluation and must be seeded in the hosted database.

[backend/catalogue/ingestion.py](backend/catalogue/ingestion.py), [backend/models/catalogue.py](backend/models/catalogue.py).

### Diagram 7 — Catalogue discovery and policy filtering

```mermaid
flowchart TD
    Q["Typed SearchFilters"] --> N["Normalize names, meal query, diet and filters"]
    N --> P["Load authenticated profile and policy"]
    P --> F["SQL: city, open, diet, allergens, quantity-adjusted budget"]
    F --> F2["SQL: restaurant/cuisine, monetary bounds, ratings, spice"]
    F2 --> MATCH["Food/name/category matching"]
    MATCH --> ETA["Distance + prep ETA; reject deadline failures"]
    ETA --> R["Rank eligible candidates"]
    R --> PER{"Personalized sort?"}
    PER -->|Yes| HIS["Rank eligible set by delivered order history"]
    PER -->|No| OUT
    HIS --> OUT["Typed results + constraints_to_carry"]
```

Catalogue names, cuisine and food terms are matched against real records. Named menu lookup uses exact/partial restaurant resolution and asks for selection when needed. Hard filters are applied before recommendation ranking. No matching results are represented explicitly, including named restaurant not found, closed or no eligible dishes. Search/menu output presents structured facts and omits free-form restaurant descriptions, including adversarial text in the supplied descriptions. Discovery does not mutate the cart.

### 8.3 ETA

`backend/policies/eta.py` validates coordinates and calculates Haversine distance with Earth radius 6371.0088 km. Estimated road distance uses a 1.25 multiplier and a constant average speed of 20 km/h:

```text
travel_minutes = max(1, ceil(haversine_km × 1.25 × 60 / 20))
dish_eta = dish.prep_minutes + travel_minutes
cart_eta = max(preparation minutes of selected dishes) + travel_minutes
```

The cart assumes concurrent preparation at one restaurant. ETA is a simulation estimate, not live routing, traffic or delivery guarantee. The lifecycle simulation uses separate accelerated transitions and is not driven by a real driver GPS feed.

Sources: [catalogue/search.py](backend/catalogue/search.py), [catalogue/schemas.py](backend/catalogue/schemas.py), [catalogue/categories.py](backend/catalogue/categories.py), [genie/menu_workflows.py](backend/genie/menu_workflows.py), [policies/profile.py](backend/policies/profile.py), [policies/eta.py](backend/policies/eta.py).

---

## 9. Low-level design: cart, budget and checkout

### 9.1 Cart integrity and mutation

Cart state is user-owned and versioned. Operations include add, set quantity, replace, remove and clear. The service locks profile/cart records and checks an expected version when supplied. It reads the existing cart and restrictions, projects an updated state, looks up current dish facts and validates the *whole proposed cart*, not just the newly requested item.

A cart may contain items from one restaurant only. Quantity/schema constraints apply; the service checks city, restaurant open flag, diet, Jain compatibility, allergen intersections, current actual prices, total cost and overall ETA. Applicable restrictions are merged and preserved. A mutation that violates policy fails instead of partially applying. Clearing/cart completion resets state as implemented. A view can report eligibility issues without pretending that the cart is safe to checkout. Profile or catalogue changes can invalidate an existing cart and are rechecked before order creation.

### Diagram 8 — Cart mutation, quote and trusted budget authorization

```mermaid
flowchart TD
    I["Explicit cart edit or accepted selection"] --> L["Lock profile / cart and validate version"]
    L --> P["Project requested state; merge retained restrictions"]
    P --> V["Validate all lines, one restaurant, total cost and ETA"]
    V -->|Eligible| SAVE["Persist state and increment version"]
    V -->|Non-budget violation| REJECT["Reject / clarify; no unsafe mutation"]
    V -->|Budget conflict, supported quote path| QUOTE["Read-only actual-price quote"]
    QUOTE --> AG{"Customer approves current quote?"}
    AG -->|No or stale| STOP["Budget unchanged; no order"]
    AG -->|Yes| TRUST["Trusted approval validates quote and versions"]
    TRUST --> SET["Authorize cart-specific spending cap"]
    SET --> L
    EX["Explicit trusted order-budget command or supported order cap"] --> SET
    SAVE --> VIEW["Return actual cart snapshot"]
```

The quote branch represents supported Genie/cart approval entry points, not a universal automatic recovery in every MCP cart tool. MCP-only calls that exceed the authorized cap cannot grant themselves extra authority.

Sources: [cart/service.py](backend/cart/service.py), [cart/schemas.py](backend/cart/schemas.py), [cart/budget_approval.py](backend/cart/budget_approval.py), [genie/budget_workflows.py](backend/genie/budget_workflows.py), [genie/budget_quotes.py](backend/genie/budget_quotes.py), [genie/chat_cart_changes.py](backend/genie/chat_cart_changes.py).

### 9.2 Checkout as a capability, not a prompt promise

`preview_order` is a required first step. It locks the checkout context, strictly validates current cart, account and relevant group constraints, creates a canonical snapshot and issues a random opaque confirmation ID with a five-minute TTL. The snapshot binds user ID, cart ID/version, profile version, delivery context, restrictions, items, total and ETA; its SHA-256 hash is stored with the hashed confirmation credential. A caller cannot invent an ID or use another user's ID.

In Genie, the raw confirmation ID is encrypted for controlled recovery and redacted from model-visible events. The current checkout state governs whether a customer affirmative reply authorizes ordinary checkout, a second high-value approval, or neither. `place_order` is excluded from the model-facing action/tool set. The trusted controller, not the model, calls placement using the actual confirmation.

### Diagram 9 — Trusted checkout and independent high-value approval

```mermaid
sequenceDiagram
    actor U as Customer
    participant G as Genie trusted controller
    participant M as MCP service
    participant D as PostgreSQL
    U->>G: Request checkout preview
    G->>M: preview_order
    M->>D: Lock profile/cart; validate and hash snapshot
    D-->>M: Store confirmation digest + five-minute expiry
    M-->>G: Current preview + confirmation ID
    G-->>U: Show actual items, total, ETA; await consent
    U->>G: Explicit confirmation
    alt Total is above INR 2000
        G-->>U: Request distinct second confirmation
        U->>G: Confirm again
        G->>D: Trusted high-value approval for current confirmation
    end
    G->>M: place_order with trusted confirmation ID
    M->>D: Lock, validate expiry, ownership, versions, snapshot and approval
    alt Invalid / expired / stale / not approved
        D-->>M: Reject
        M-->>G: Error; order not created
        G-->>U: Explain / request fresh preview
    else Valid
        D-->>M: Atomic order, order items/events, token consumption, cart clearing
        M-->>G: Grounded order result
        G-->>U: Simulated order placed
    end
```

A consumed valid confirmation retry returns the existing order where the replay path permits it, rather than another order. Expired IDs are rejected. Row locks, snapshot revalidation and transactional order creation/consumption/cart clearing prevent stale or duplicate side effects.

**External MCP boundary:** an external assistant receives its own preview/confirmation ID and is instructed to obtain explicit customer approval before calling `place_order`. The backend enforces the token, ownership, TTL, snapshot and high-value flag, not a proof that a human uttered “yes” outside Genie. Independent high-value approval is deliberately not exposed as an MCP tool. Thus MCP-only high-value placement remains blocked without a separate trusted account approval path. This is intentional, and should not be described as a complete MCP-only second-consent flow.

Sources: [orders/checkout.py](backend/orders/checkout.py), [orders/router.py](backend/orders/router.py), [genie/consent.py](backend/genie/consent.py), [genie/controller.py](backend/genie/controller.py), [genie/dispatch.py](backend/genie/dispatch.py), [mcp/checkout_contract.py](backend/mcp/checkout_contract.py).

---

## 10. Low-level design: orders, history and personalization

### Diagram 10 — Simulated order lifecycle

```mermaid
stateDiagram-v2
    [*] --> PLACED
    PLACED --> ACCEPTED
    ACCEPTED --> PREPARING
    PREPARING --> OUT_FOR_DELIVERY
    OUT_FOR_DELIVERY --> DELIVERED
    PLACED --> CANCELLED
    ACCEPTED --> CANCELLED
    DELIVERED --> [*]
    CANCELLED --> [*]
```

The order records the purchase snapshot, line items and persistent transition history. The worker advances due records in batches; row locks with skip-locked behavior allow processing without duplicate transitions. Scheduled transitions are caught up following downtime. The lifecycle is accelerated for simulation (initial transition delay 5 seconds; subsequent configured 5, 8 and 12 second delays). Cancellation is allowed only while PLACED or ACCEPTED, after advancing overdue transitions; a delayed worker cannot extend the cancellation window. Tracking/cancellation filter by authenticated order owner. The frontend polls selected order details approximately every five seconds.

**Personalization:** `catalogue/personalization.py` loads a bounded set of the user's delivered orders (not other users or cancelled orders), derives preference signals for dish, restaurant, cuisine and spice and re-ranks already eligible candidates when personalized sorting is requested. History cannot bypass diet, allergens, budget or deadline constraints. Empty history is represented explicitly. This is lightweight history-based ranking, not model fine-tuning, cross-user recommendations or an unrestricted long-term memory system.

Sources: [orders/lifecycle.py](backend/orders/lifecycle.py), [orders/worker.py](backend/orders/worker.py), [catalogue/personalization.py](backend/catalogue/personalization.py), [catalogue/preferences.py](backend/catalogue/preferences.py), [genie/order_workflows.py](backend/genie/order_workflows.py).

---

## 11. API and MCP contracts

The required public MCP path is **`/mcp`**. The official Python MCP SDK runs Streamable HTTP in stateless JSON-response mode under a bearer authentication gateway. Tools use typed parameters and structured outputs; service execution is transactional. A fresh evaluation bearer token is obtained through **`POST /api/eval/token`**.

Example request body (no secrets):

```json
{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":300}
```

Response contract: `{"token":"<fresh evaluation MCP bearer token>"}`. Send the token as the `Authorization: Bearer TOKEN` header to the remote MCP endpoint. The four diet codes are `veg`, `jain`, `eggetarian`, `nonveg`. A fresh profile is created for each evaluation request. See the README for setup and test-token examples.

### 11.1 Required tool contracts and additional tools

| Tool name (exact) | Main input and output | Business behavior |
| --- | --- | --- |
| `search_restaurants` | Typed discovery/filter arguments → structured search results and interaction guidance | Read only; apply catalogue eligibility; return candidate IDs, prices, ETA and constraints |
| `get_menu` | Restaurant ID and supported filters → menu | Read only; eligible menu, actual restaurant and dishes |
| `add_to_cart` | Dish ID, quantity, optional version/constraints → cart | Validate proposed complete cart; no order |
| `view_cart` | No additional input → cart | User-scoped current cart and issues |
| `preview_order` | No additional input → checkout preview and confirmation ID | Generate snapshot-bound ID and guide client to await approval |
| `place_order` | Confirmation ID → simulated order | Validate capability, current snapshot, user and high-value approval |
| `track_order` | Order ID → status and timeline | Owned order only |
| `cancel_order` | Order ID → updated order | Owned order and cancellable status only |
| `update_cart` (additional) | Operation, target/replacement ID, quantity, optional expected version and constraints | Set quantity/remove/replace/clear |
| `plan_group_order` (optional) | Group request → eligible grouped plan, split and opaque token where applicable | Read-only manual group planning |
| `apply_group_order` (optional) | Group plan token → staged exact cart / allocation | Validate token and plan; no checkout consent |

No required name or endpoint is renamed. The nine ordinary tools include `update_cart`; the two group-specific tools can be disabled with `MCP_GROUP_ORDERS_ENABLED=false`. The personal internal Genie MCP client expects the nine ordinary tools; group-chat collaboration is a REST path, not an addition to the required MCP contract.

Search supports `dish_query`, `restaurant_name` or `restaurant_id`, category, dietary and allergy fields, quantity, budget, unit/total price bounds, rating, spice, ETA, sorting and `respect_cart`. A named dish is not the entire natural-language sentence. On existing-cart changes, carry effective restrictions from search results into supported cart constraints. Search budgets do not reserve unused capacity in an existing cart; inspect the cart and validate actual aggregate cost. Discovery interaction metadata can ask one focused question or instruct the client to await selection; it is guidance, not proof of user consent.

### 11.2 Representative REST API routes

| API | Purpose |
| --- | --- |
| `GET /health`, `GET /ready` | Process liveness, database readiness |
| `POST /api/auth/signup`, `POST /api/auth/login`, `GET /api/auth/me` | Identity and session |
| `PUT /api/auth/profile`, `POST /api/auth/mcp-token`, `POST /api/auth/logout` | Profile, scoped MCP credential, revocation |
| `POST /api/eval/token` | Fresh test identity with requested profile |
| `POST /api/catalogue/search`, `GET /api/catalogue/restaurants/{restaurant_id}/menu`, `POST /api/catalogue/restaurants/{restaurant_id}/menu/search` | Catalogue search and menu retrieval |
| `/api/cart` and its item/change/approval routes | Cart state and trusted cart-change workflows |
| `/api/orders` and its preview/place/approve/track/cancel routes | Checkout and order lifecycle |
| `GET /api/genie/workspace`, `/api/genie/conversations` | Personal conversation workspace |
| `POST /api/genie/conversations/{conversation_id}/turns` | Claim/submit a personal turn |
| `GET /api/genie/conversations/{conversation_id}/turns/{turn_id}/events` | SSE journal |
| `POST /api/genie/conversations/{conversation_id}/turns/{turn_id}/recover` | Explicit recovery request |
| `/api/groups` | Authenticated collaborative rooms, invites, lobby, chat, choices, readiness, plan/stage |
| `/mcp` | MCP protocol endpoint |

Catalogue routes and the full typed REST contracts are defined in the backend routers and FastAPI OpenAPI documentation at `/docs`. Not every backend route is exposed by the browser gateway: it deliberately allowlists appropriate paths and excludes independent sensitive authorization endpoints from direct browser forwarding.

Sources: [backend/main.py](backend/main.py), [mcp/server.py](backend/mcp/server.py), [mcp/tools.py](backend/mcp/tools.py), [mcp/group_tools.py](backend/mcp/group_tools.py), [mcp/discovery_contract.py](backend/mcp/discovery_contract.py), [mcp/execution.py](backend/mcp/execution.py), [frontend/src/lib/server/routes.ts](frontend/src/lib/server/routes.ts).

---

## 12. Data model and persistence

All state belongs to an authenticated user or an explicitly authorized group. The following diagrams summarize relationships defined in SQLAlchemy models and migrations; they are not an exhaustive schema dump. Important JSON state is identified instead of inventing normalized tables that do not exist in RC12.

### Diagram 11 — Commerce and identity ERD

```mermaid
erDiagram
    USERS ||--o| USER_PROFILES : owns
    USERS ||--o{ ACCESS_TOKENS : holds
    USER_PROFILES ||--o{ USER_ALLERGENS : has
    RESTAURANTS ||--o{ DISHES : offers
    DISHES ||--o{ DISH_ALLERGENS : contains
    ALLERGENS ||--o{ DISH_ALLERGENS : classified
    USERS ||--o| CARTS : owns
    RESTAURANTS |o--o{ CARTS : selected
    CARTS ||--o{ CART_ITEMS : includes
    DISHES ||--o{ CART_ITEMS : referenced
    CARTS ||--o{ CART_ALLERGENS : retains
    USERS ||--o{ CHECKOUT_CONFIRMATIONS : receives
    CARTS ||--o{ CHECKOUT_CONFIRMATIONS : snapshot
    USERS ||--o{ ORDERS : places
    RESTAURANTS ||--o{ ORDERS : fulfills
    CHECKOUT_CONFIRMATIONS ||--o| ORDERS : authorizes
    ORDERS ||--o{ ORDER_ITEMS : contains
    DISHES ||--o{ ORDER_ITEMS : referenced
    ORDERS ||--o{ ORDER_EVENTS : tracks
```

### Diagram 12 — Genie and collaborative state ERD

```mermaid
erDiagram
    USERS ||--o{ GENIE_CONVERSATIONS : owns
    GENIE_CONVERSATIONS ||--o{ GENIE_TURNS : contains
    GENIE_TURNS ||--o{ GENIE_EVENTS : journals
    USERS ||--o{ GENIE_CHECKOUTS : owns
    GENIE_CONVERSATIONS ||--o{ GENIE_CHECKOUTS : handles
    GENIE_TURNS ||--o{ GENIE_CHECKOUTS : preview_turn
    CHECKOUT_CONFIRMATIONS ||--o| GENIE_CHECKOUTS : references
    USERS ||--o{ GROUP_ROOMS : organizes
    GROUP_ROOMS ||--o{ GROUP_ROOM_MEMBERS : includes
    USERS ||--o{ GROUP_ROOM_MEMBERS : joins
```

Relationships reflect domain ownership and references; composite keys, nullable fields and lifecycle-specific constraints are defined by the actual models. User and cart allergen codes are stored against their owners and validated through application policy; unlike dish-allergen links, those two code columns do not have foreign keys to the catalogue allergens table. Genie checkout ownership is enforced through composite conversation, turn and confirmation foreign keys. Its confirmation digest is unique.

### 12.1 Important state

| Table/domain | Key persisted facts and integrity |
| --- | --- |
| `users`, `user_profiles` | UUID identity, normalized login, saved diet/address/coordinates, budget, profile version |
| `access_tokens` | Credential digest, audience, expiry/revocation and ownership |
| `allergens`, `user_allergens`, `dish_allergens` | Canonical exclusion codes and associations |
| `restaurants`, `dishes` | Actual catalogue, cuisine, rating, openness, coordinates, prep time, paise, spice and diet flags |
| `carts`, `cart_items`, `cart_allergens` | User ownership, selected restaurant, item quantities, restrictions, approved budget tied to profile version, cart version |
| `checkout_confirmations` | Token digest, user/cart/profile binding, immutable snapshot/hash, expiry, high-value approval, consumption status |
| `orders`, `order_items`, `order_events` | Confirmation reference, owner, order-time facts, total, lifecycle and immutable event facts |
| `genie_conversations` | Owner, context JSON and version, intent execution and pending interaction data |
| `genie_turns`, `genie_events` | Request ID, turn status/lease and persisted ordered tool/response journal |
| `genie_checkouts` | Trusted conversation consent, encrypted confirmation reference and state |
| `group_rooms`, `group_room_members` | Owner, membership composite key, room version/status, invite digest/expiry, JSON settings/chat state, member preferences, profile-readiness versions, staging data |

Versioned migrations create and strengthen relationships; RC12 shared chat state is added by migration `f1a09c10a002`. Collaboration messages, selection state and bill allocation are represented within the room's validated JSON state, not separate chat-message or payment tables.

References: [models/identity.py](backend/models/identity.py), [models/catalogue.py](backend/models/catalogue.py), [models/cart.py](backend/models/cart.py), [models/order.py](backend/models/order.py), [models/genie.py](backend/models/genie.py), [models/group.py](backend/models/group.py), [migrations/versions](migrations/versions).

---

## 13. Collaborative group ordering

RC12 supports two related but distinct experiences.

1. **Manual group planner:** the host proposes participant preferences, meal/dish choices, quantities, per-person/overall budget, ETA and bill split. `plan_group_order` computes a single-restaurant feasible minimum-cost allocation with shared strict diet and combined exclusions. It is read-only. A valid opaque five-minute plan token is tied to user/profile/cart/catalogue evidence. `apply_group_order` stages the accepted exact plan into an empty cart; it cannot authorize a budget increase or checkout.
2. **Shared group chat:** an organizer creates an authenticated room and shares an expiring opaque invitation; each participant joins as their own account, sets personal budget, confirms readiness, exchanges messages and selects food from bounded catalogue suggestions. This is a dedicated collaborative REST workflow using actual catalogue and shared policy validation, not the unrestricted personal LLM agent.

### Diagram 13 — RC12 group room sequence

```mermaid
sequenceDiagram
    actor O as Organizer
    actor P as Participant
    participant A as Group REST services
    participant C as Shared catalogue/cart policy
    participant D as PostgreSQL
    O->>A: Create room, group budget, expected members
    A->>D: Persist room, owner, invitation digest / expiry
    A-->>O: Invite link
    P->>A: Authenticate and join with opaque token
    A->>D: Membership and readiness record
    P->>A: Confirm personal settings / readiness
    O->>A: Start chat after all ready
    A->>D: Validate profile versions; freeze lobby phase
    P->>A: Request suggestions / choose dishes
    A->>C: Shared diet and allergens, location, remaining budget
    C-->>A: Eligible candidates
    A->>D: Persist room selections, validate bill and version
    P->>A: Confirm own selections
    O->>A: Stage combined order when all confirmed
    A->>C: Revalidate room, profiles, allocation and empty organizer cart
    C-->>O: Staged cart + bill breakdown
    O->>C: Standard preview and explicit checkout approval
    C->>D: Standard order transaction and group staging validation
```

### 13.1 Business rules

- Invitations are opaque, expiring capabilities; stored digests, explicit join, invite rotation/revocation and membership checks prevent unauthenticated room access. Browser invitation tokens are carried in URL fragments and authenticated requests, not backend URL paths or query strings.
- The organizer's saved address/city determines delivery. The strictest applicable diet and union of participant allergens constrain shared choices. Participant settings cannot weaken saved profile restrictions.
- The backend checks personal selection cost, personal bill share, combined group cap, quantity and one-restaurant consistency. The equal split uses integer paise and deterministic remainder allocation; itemized split reflects chosen items.
- Each participant confirms their own selections. A profile, room or membership change invalidates stale plans/readiness. Shared chat state and room version are persisted; room writes are membership/organizer authorized.
- Organizer alone stages accepted combined allocation into the organizer's empty cart. Subsequent checkout uses original checkout security, including independent high-value approval. Staged group checkout is revalidated against room/member profile versions and allocation.
- Existing individual orders and personal chat remain separate. Group bill split is informational; organizer pays once in the simulated flow. No real payment collection, emails or multi-party financial transfers.

Sources: [group_orders/planner.py](backend/group_orders/planner.py), [group_orders/service.py](backend/group_orders/service.py), [collaborative_groups/service.py](backend/collaborative_groups/service.py), [collaborative_groups/chat.py](backend/collaborative_groups/chat.py), [collaborative_groups/router.py](backend/collaborative_groups/router.py), [collaborative_groups/checkout_guard.py](backend/collaborative_groups/checkout_guard.py), [frontend/src/components/genie/group-chat.tsx](frontend/src/components/genie/group-chat.tsx).

---

## 14. Frontend, streaming and recovery

### 14.1 Frontend composition

The Next.js frontend provides login/signup, profile fields, a conversation workspace with history/sidebar, chat tool-event rendering, live cart and checkout controls, an order detail/timeline panel, group lobby and shared-chat workspace. The server-side gateway manages the session cookie, validates origin on relevant state-changing routes, restricts exposed backend paths, and forwards SSE. The frontend does not trust browser-supplied bearer credentials for forwarding. Personal streams and group polling are separate mechanisms.

Sources: [frontend/src/components/genie/workspace.tsx](frontend/src/components/genie/workspace.tsx), [chat-turn.tsx](frontend/src/components/genie/chat-turn.tsx), [cart-panel.tsx](frontend/src/components/genie/cart-panel.tsx), [orders-panel.tsx](frontend/src/components/genie/orders-panel.tsx), [frontend/src/lib/use-genie.ts](frontend/src/lib/use-genie.ts), [frontend/src/lib/genie-stream.ts](frontend/src/lib/genie-stream.ts).

### Diagram 14 — Durable turn, visible tool trace and recovery

```mermaid
sequenceDiagram
    participant B as Browser
    participant F as Next.js gateway
    participant G as Genie API/controller
    participant D as PostgreSQL journal/state
    participant M as MCP
    B->>F: Submit turn with client request ID
    F->>G: Forward session-authenticated request
    G->>D: Claim turn or return existing request
    G-->>F: Accepted turn identity
    F-->>B: Accepted turn identity
    B->>F: Subscribe to turn events
    F->>G: Open SSE stream with resume cursor
    G->>D: Read persisted events
    G->>D: Persist execution RUNNING / lease
    G->>M: Execute validated tool
    M-->>G: Typed outcome
    G->>D: Persist tool result / progress / final response
    G-->>F: SSE event sequence
    F-->>B: Visible tool trace and grounded response
    opt Browser disconnects
        B->>F: Reconnect from last event sequence
        F->>G: Replay requested journal range
        G->>D: Read later events
        G-->>F: Replay journal events
        F-->>B: Replay without repeating commerce mutation
    end
```

Client request IDs deduplicate turn submissions. Conversation ownership, turn leases and version fencing guard concurrent requests. The application persists execution state before side effects and logs safe tool result evidence (sensitive values redacted). The stream exposes sequence-ordered persisted events and final content, not necessarily raw provider token-by-token output. On interruption the browser can resume the event stream. If a mutation outcome is uncertain, the system records recovery-required state and uses explicit reconciliation rather than automatically retrying a possibly completed action. This is an intentional safety/availability trade-off.

Sources: [genie/router.py](backend/genie/router.py), [genie/state.py](backend/genie/state.py), [genie/executor.py](backend/genie/executor.py), [genie/recovery.py](backend/genie/recovery.py), [models/genie.py](backend/models/genie.py).

---

## 15. Security and trust boundaries

| Threat / failure | Implemented control | Boundary / limitation |
| --- | --- | --- |
| Cross-user cart, order or conversation access | Bearer/API identity, user-scoped queries, ownership checks, database relationships | Not authorized by model IDs or client-provided identity |
| Prompt injection in restaurant descriptions | Free-form descriptions omitted from discovery output; untrusted-data instructions; independent plan and policy checks | Catalogue and prompt text are never elevated to privileges |
| Model invents a food or tries to add unauthorized item | Typed intent compiler, original request validation, grounded step-result evidence, service resolves actual dish | Model outputs do not create catalogue facts |
| Model drops restriction | Normalize, independently parse and merge protected requirements; commerce re-read saved profile and cart restrictions | Verified catalogue allergy data only; external MCP requests must represent new request-specific facts in tool parameters |
| Closed restaurant / wrong city | Search eligibility and cart/checkout policy checks | Restaurant open flag is supplied catalogue state |
| Budget bypass | Integer-paise total, authorized cap, version-bound trusted budget approval | Discovery price filtering/quotation cannot authorize spending |
| Stale, guessed or replayed confirmation | Random capability, digest, expiry, owner/version/snapshot checks, atomic consumption and idempotent replay | External ordinary MCP client still must solicit human consent |
| High-value checkout | Distinct trusted second approval strictly above ₹2,000 | MCP-only authority cannot grant extra approval |
| Duplicate/uncertain mutation | Request deduplication, leases, durable journal, cart fences, explicit recovery | May stop and ask for verification instead of claiming success |
| Shared room impersonation/budget leakage | Immutable membership ID, organizer controls, expiring invitation, visibility filtering and profile version validation | Email mailbox ownership not separately verified |
| Credential and PII exposure | Server-only credentials, token digests, encrypted checkout data, payload redaction, restricted gateway | Production secret scanning of current tree and Git history is a separate release check |

The security boundary is **server-side**. The prompt reinforces expected behavior for Genie's and external assistants' use of tools, but only authenticated commerce services, policy validators and trusted confirmation flows can authorize a mutation. This design defends against model failures rather than relying solely on model compliance.

---

## 16. Architectural decisions and trade-offs

| Decision | Benefit | Cost / trade-off |
| --- | --- | --- |
| Modular monolith and shared PostgreSQL | Consistent transactions and one implementation of commerce policy for REST/MCP | Coarser independent scaling; backend and DB availability matter |
| Hybrid deterministic + semantic routing | Avoids model calls for recognized requests; better reproducibility of sensitive decisions | More explicit routing, parser and regression maintenance |
| Semantic goals vs model-selected raw execution | Compact output and separate authorization; provider independence | Complex or unrepresentable language may need clarification |
| Typed internal plan + LangGraph | Explicit dependency, step evidence, state and controlled pauses | More state bookkeeping; not arbitrary parallel autonomous execution |
| Internal MCP even within backend topology | Same contracts as external clients and independent integration checks | Additional HTTP/tool discovery overhead |
| PostgreSQL transactional locking and integer paise | Reliable money and order consistency | Database migrations, concurrency and operational management |
| Hard filtering before ranking | No preference boost can reintroduce excluded dishes | Infeasible requests safely yield fewer or zero options |
| Exact/approximate price comparisons separate from budget | Richer prompts without treating a price target as permission to spend | More parsing and scope handling |
| Consent token + second trusted high-value approval | Version-bound checkout, replay protection, separation from AI authority | Additional interaction; no MCP-only approval path for high-value orders |
| Durable context/journal | Resume and reconcile without repeating uncertain operations | More storage and execution bookkeeping |
| SSE personal turns; polling for orders/groups | Simpler reliable real-time-ish UI using deployed HTTP infrastructure | Polling lag/traffic; order status is not pushed into personal chat via a dedicated event channel |
| History-based preference ranking | Explainable, scoped recommendations without training | Cold-start users and finite catalogue coverage |
| Single-restaurant group allocation | Consistent delivery and shared budget/policy validation | Cross-restaurant or incompatible group choices may be infeasible |
| Simulated distance and accelerated lifecycle | Deterministic, testable challenge behavior | Not traffic-aware logistics or production delivery timing |

---

## 17. Evaluation, traceability and limitations

### 17.1 Requirement traceability

| Brief | Implementation / evidence | RC12 status |
| --- | --- | --- |
| M1 auth/profile/user isolation | Auth service, bearer audience, user-owned cart/order and conversation rows | Implemented |
| M2 commerce and simulator | Catalogue search, ETA, versioned cart, checkout, order lifecycle worker | Implemented |
| M3 MCP | Required `/mcp`, `/api/eval/token`, eight tool names, typed schemas and token-based confirmation; SDK/Inspector and public MCP checks reported | Implemented; remote deployment must be independently verified |
| M4 natural-language Genie | Hybrid resolver, structured goal compiler, contextual edits, clarification and trusted checkout | Implemented; dependent on configured flags and provider |
| M5 guardrails | Original-prompt authority checks plus shared backend policy and independent high-value approval; injected descriptions excluded | Implemented against catalogue metadata |
| M6 at least 25 sample intents | `evals/run.py` executes/scored 40 sample intents; aggregate and case-level measurements | Implemented, documented 40-intent RC12 run |
| G1 streaming + tool activity | Personal SSE and durable tool events, live cart | Implemented |
| G2 memory from past orders | Delivered-order history ranking on request | Implemented |
| G3 pushed order status in chat | Order panel and simulated timeline, periodically refreshed | Partial; no dedicated push channel into personal chat |
| Bonus: shared invitation group orders | Manual plan tools + persistent room/lobby/shared selection and organizer checkout | Implemented; full multi-account post-RC12C browser walkthrough has not been recorded |
| Bonus: voice / weather / time-of-day recommendations | Not part of verified RC12 implementation | Not claimed |
| Bonus: Hinglish | Prompt includes language handling guidance in alternate agent path | Not independently verified as a complete bilingual feature |

### 17.2 Evaluation design and evidence

The evaluator uses fresh evaluation users, real conversation and MCP calls, independently scores expected outcomes from cart/preview/order/tool evidence, and reports task success, constraint violations, calls, latency, token usage and inference cost. Distinct black-box and trusted-approval checks exercise MCP semantics, negative cases and user isolation. `evals/mcp_external.py` is a separate direct-contract harness and does not represent official hidden tests. Test and evaluation scripts, datasets and model configuration are distinct from the application runtime.

| Metric | Final RC12 documented results (`17cc948`, documentation push `71d05af`) |
| --- | ---: |
| Original sample intents attempted | 40 |
| Scored | 40 |
| Passed | 34 |
| Failed | 6 |
| Task success | **85%** |
| Observed constraint violation cases / violations | **0 / 0** |
| Average MCP tool calls | 2.5 |
| Average end-to-end latency | 19.59 s |
| Input / output tokens | 17,306 / 4,514 |
| External inference charges | USD 0.00 |

The documented RC12 run was performed locally on 27 December 2026 using Ollama `qwen3.6:27b`; local hardware, electricity and operating cost are excluded. Failed RC12 intents: 5, 6, 15, 20, 29, 34. These results preserve the supplied 40-intent dataset and scoring criteria.

Reported RC12 evidence also includes full backend regression passed, frontend typecheck/tests/production build passed, independent public MCP guardrails 17/17, trusted customer approval integration 5/5, live MCP smoke listing 11 tools, temporary evaluation user cleanup and group-order API regression tests passed. These are project-recorded results, not a new evaluation run or an official hidden-test score. See [EVALUATION.md](EVALUATION.md) for methodology, failure context and report paths. Raw challenge data and generated private evidence are intentionally not committed.

### 17.3 Limitations and release verification

- Verify the public deployed backend URL, flags/model, seeded dataset and migration revision; perform a fresh incognito/demo walkthrough and remote MCP smoke before claiming production parity.
- Verify source and Git history for secrets separately; environment templates are not production credentials.
- Current user profiles and metadata are the authoritative allergy data; real-world cross-contact cannot be certified. Unknown catalogue coverage fails closed.
- ETA and order events are simulated; no payments, actual merchant fulfillment or real traffic/sensor data.
- Natural-language interpretation is bounded by supported intent vocabulary, explicit parsing, catalogue coverage and provider behavior. Unsupported conditions or ambiguous references may need clarification.
- External MCP clients must manage conversation/consent outside Genie and pass supported request constraints. Independent high-value approval cannot be granted by an MCP tool.
- Group ordering enforces one restaurant and shared restrictions, uses polling and bounded catalogue suggestions; no separate multi-user LLM planner or payment system.
- Future enhancements could include dedicated push order notifications, stronger hosted deployment observability, measured bilingual/voice support, and expanded policy/intent coverage. These are not claimed as delivered RC12 features.

The central engineering goal is to make the model useful for understanding users while keeping food availability, safety restrictions, spending authority and actual order creation under explicit, testable business-layer control.
