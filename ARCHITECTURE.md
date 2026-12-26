# Twiggy Genie - System Architecture

## 1. Architectural overview

Twiggy Genie is a modular monolith consisting of a commerce backend,
an authenticated MCP server and a conversational web agent.

    External MCP client
             |
             v
    Authenticated MCP server <------------------+
             |                                  |
             v                                  |
    Shared commerce services                    |
             |                                  |
    Deterministic policy enforcement            |
             |                                  |
             v                                  |
         PostgreSQL                             |
             ^                                  |
    Persistent order worker                     |
                                                |
    Next.js frontend --> Genie conversation API |
                              |                 |
                      Intent resolution         |
                              |                 |
                    LangChain, when needed      |
                              |                 |
                   Deterministic plan compiler  |
                              |                 |
                      LangGraph execution ------+

The two agent paths share the same authenticated commerce tools.
External MCP clients do not depend on Genie's internal model.

## 2. Frontend

The Next.js application provides:

- Authentication and preference management.
- Persistent conversation workspace.
- Streaming assistant responses.
- Visible tool execution.
- Live cart and checkout controls.
- Order history and tracking.

The server-side frontend gateway manages authenticated sessions,
restricts exposed backend routes and forwards SSE streams.

Browser-supplied bearer credentials are not trusted by the gateway.
Sensitive authorization endpoints are excluded from browser access.

## 3. Authentication and persistence

API and MCP credentials use separate audiences.

Tokens are hashed and validated per request, and commerce resources
are scoped to the authenticated user.

The evaluation endpoint creates independent test users with the
requested profile and returns an MCP bearer token.

PostgreSQL persists profiles, catalogue data, carts, orders,
conversation state, execution records and consent information.

## 4. Hybrid intent architecture

Genie uses deterministic processing wherever possible.

    User message
         |
    Trusted consent and contextual resolution
         |
    Is the intent deterministically resolvable?
       /                            \
     Yes                             No
      |                               |
      |                       LangChain semantic
      |                         interpretation
      |                               |
      +---------------+---------------+
                      |
             Validated action plan
                      |
               LangGraph execution
                      |
                MCP tool calls
                      |
              Grounded response

Explicit requests, contextual edits and supported conversation
continuations can be resolved without an LLM.

Unresolved semantic requests use compact structured extraction of
customer goals, food parameters, constraints and preferences.

The model does not directly authorize commerce mutations.

The deterministic compiler translates interpreted goals into
validated workflows, including composite requests.

Independent authorization checks ensure that model interpretations
cannot silently weaken required restrictions or invent authorization.

## 5. Workflow orchestration

LangGraph executes typed action plans with ordered dependencies.

The workflow supports:

- Food discovery and guided recommendations.
- Cart additions and contextual quantity edits.
- Selection of previously offered recommendations.
- Checkout preview.
- Order tracking and management where supported.

A composite ordering request can become:

    Discover eligible food
             |
    Read authoritative cart
             |
    Add validated item
             |
    Generate checkout preview
             |
    Wait for explicit user confirmation

Plan progress and pending interactions persist in PostgreSQL.

Invalid, expired or stale selections cannot be reused.
Uncertain mutations are not automatically replayed.

## 6. Catalogue and recommendations

The supplied catalogue is validated before transactional ingestion.

Discovery applies city, restaurant availability, diet, allergen,
budget, quantity and ETA constraints before ranking.

Ranking supports relevant factors such as dish rating, proximity,
price and delivery time.

Guided discovery and unavailable-food recovery share a deterministic
recommendation policy.

When the requested restaurant or dish cannot be found, Genie can
offer eligible alternatives without silently adding unrelated food.

Raw restaurant descriptions are treated as untrusted data and
excluded from recommendation tool results.

## 7. Budget handling

Explicit request budgets take priority over saved default budgets
when independently verified.

When no request-specific budget is supplied, discovery initially
respects the saved profile budget.

If suitable food exists outside that budget, a read-only price
quotation may be used to request temporary authorization.

Temporary budget authorization is scoped to the user's cart and
does not permanently change the saved profile budget.

No quotation is fabricated when a matching dish is unavailable.

Budget approval does not constitute approval to place an order.

## 8. Cart integrity

Cart operations are transactional and versioned.

Database constraints enforce single-restaurant cart integrity,
and locking protects concurrent modifications.

The backend independently validates:

- Dish availability.
- Dietary restrictions.
- Allergens.
- Quantity.
- Authorized budget.
- Applicable request constraints.

Model-generated arguments cannot bypass these rules.

## 9. Checkout authorization

Opaque confirmation IDs bind the authenticated user, cart version
and exact checkout snapshot.

They expire after five minutes.

The trusted Genie controller handles conversational order consent.
The model-facing intent vocabulary cannot directly authorize order
placement.

Orders above INR 2000 require an independent second confirmation.

Order creation, confirmation consumption and cart clearing occur
in one transaction.

Repeated valid requests do not create duplicate orders.

External MCP clients must obtain user consent before invoking
place_order. Independent high-value approval is not exposed as
an MCP tool.

## 10. Streaming and recovery

Conversation turns and tool events are persisted.

Client-generated request identifiers deduplicate turn submissions.

Server-Sent Events stream the durable execution journal to the
frontend. Sequence-based replay allows the browser to reconnect
without repeating commerce mutations.

Execution leases and cart version fencing support interrupted
operation recovery.

Uncertain mutations are never automatically retried.

## 11. Order simulation

A persistent worker advances the simulated lifecycle:

    PLACED
      |
    ACCEPTED
      |
    PREPARING
      |
    OUT_FOR_DELIVERY
      |
    DELIVERED

Order state and the next scheduled transition persist in PostgreSQL.

Row locking allows the worker to safely process due orders.
Missed transitions can recover after downtime.

Cancellation is restricted to eligible states before preparation.

## 12. MCP server

The official Python MCP SDK exposes typed tools over authenticated
Streamable HTTP.

The gateway authenticates every HTTP exchange and passes a trusted
request-local identity into shared commerce services.

The LLM, if present, does not control database identity or override
commerce policies.

MCP tools execute through isolated database transactions.

## 13. Model providers

Genie uses a shared provider interface supporting Ollama, OpenAI,
Groq and Gemini integrations.

The verified evaluation configuration uses local Ollama inference
with qwen3.6:27b.

LangChain manages semantic prompt execution and structured
interpretation. LangGraph manages deterministic workflow execution.

LLM inference and commerce execution remain separate.

Provider credentials are configured server-side and excluded from Git.

## 14. Verification and limitations

The final sample evaluation achieved:

- 36 of 40 tasks passed.
- 90 percent task success.
- Zero recorded constraint violations.
- 2.77 average MCP tool calls.
- 10.51 seconds average end-to-end latency.

The latest reported backend regression contains 416 passing tests.

The 40-intent evaluation metrics above belong to revision cb3a5d6.
They have not been recomputed for revision 28abc7b.

Catalogue availability can prevent otherwise valid requests from
being fulfilled. Genie must not fabricate availability, prices
or successful orders.

The measured sample results do not guarantee hidden-test performance.

Preference learning and bonus features are outside the current
frozen implementation scope.

Render startup support has been implemented for the API and
order simulator. External production verification remains separate
from the recorded local verification.

See EVALUATION.md for the detailed evaluation results.

## 15. Deterministic restaurant menu discovery

Implementation:

- `backend/genie/menu_workflows.py`
- `backend/genie/structured_controller.py`

Recognized restaurant requests can bypass semantic model inference.

    User message
         |
    Restaurant-name resolution
         |
    Exact or partial catalogue match
         |
    Clarification when selection is ambiguous
         |
    Authenticated get_menu tool
         |
    Eligible menu response

The workflow supports explicit menu requests, partial restaurant
names and restaurant-name-only messages.

Restaurant discovery is scoped to the applicable delivery context.
Dietary, allergen and budget constraints remain enforced.

Menu discovery is read-only and does not modify the cart.

Unresolved food discovery requests retain the normal semantic
interpretation and recommendation path.

## 16. Meal category discovery

Implementation:

- `backend/catalogue/categories.py`
- `backend/catalogue/search.py`
- `backend/catalogue/schemas.py`
- `backend/genie/intent_resolver.py`

Category-aware discovery extends the existing catalogue search
and intent resolution capabilities.

The category layer does not replace backend eligibility checks.
Recommendations remain grounded in available catalogue items.

## 17. Contextual cart operations and budget authorization

Implementation:

- `backend/cart/budget_approval.py`
- `backend/cart/recommendations.py`
- `backend/cart/router.py`
- `backend/genie/chat_cart_changes.py`
- `backend/genie/intent_authority.py`

Deterministic cart additions and contextual cart changes extend
the existing conversational commerce workflow.

Budget authorization can be reused within its applicable
cart-specific scope, subject to backend validation.

Saved profile budgets are not permanently changed by temporary
cart authorization.

Budget approval does not authorize order placement.

## 18. Saved allergen references

Genie resolves references to saved customer allergens using
the authenticated customer profile.

This extends contextual intent resolution without allowing
the language model to bypass mandatory allergen restrictions.

## 19. Structured provider integration

Implementation:

- `backend/genie/providers/chat_completions.py`
- `backend/genie/providers/factory.py`
- `backend/genie/providers/schema.py`
- `backend/genie/semantic_intent.py`
- `backend/genie/semantic_schema.py`

Groq GPT OSS integration supports strict structured intent extraction.

Provider output is interpreted through the structured intent
pipeline rather than granting the model direct commerce authority.

Provider failure diagnostics support troubleshooting while
preserving the separation between inference and commerce execution.

## 20. Frontend commerce integration

Updated components:

- `frontend/src/components/genie/chat-turn.tsx`
- `frontend/src/components/genie/workspace.tsx`
- `frontend/src/lib/genie-api.ts`
- `frontend/src/lib/genie-contracts.ts`
- `frontend/src/lib/use-genie.ts`
- `frontend/src/lib/server/routes.ts`

These changes integrate the enhanced cart and contextual budget
workflows with the conversational frontend.

The authenticated backend remains the authority for cart state,
budget authorization and checkout validation.

## 21. Deployment startup

`scripts/render_start.sh` provides Render startup support for
the API and persistent order simulator.

Deployment configuration must supply the required database,
authentication, model-provider and MCP environment settings.

No real payment processing or restaurant transactions are performed.

## 22. RC12 collaborative shared chat

The organizer creates an authenticated group with an expected
participant count, shared budget and personal budget.

Invited members set their own budgets and confirm readiness.
The organizer's profile supplies the delivery location.
Participant profile restrictions are applied automatically.

After everyone is ready, the organizer starts the shared chat.
Members can exchange messages, request catalogue recommendations
and select multiple dishes within their declared personal caps.

The backend independently enforces:

- Membership and organizer authorization.
- Personal and combined group budgets.
- Shared diet and allergen restrictions.
- Single-restaurant and delivery constraints.
- Exact integer-paise bill calculation.
- Profile, room and cart version validation.
- Explicit organizer-only staging and final checkout approval.
- Separate approval for orders above INR 2000.

Shared conversations and selections are persisted in group room
state. The Next.js workspace exposes group chats in the sidebar
and displays personal selections and the combined bill separately.

The existing personal ordering workflow and public MCP tools
remain available.

Database migration: f1a09c10a002.
