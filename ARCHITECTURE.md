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

The latest reported backend regression contains 414 passing tests.

Catalogue availability can prevent otherwise valid requests from
being fulfilled. Genie must not fabricate availability, prices
or successful orders.

The measured sample results do not guarantee hidden-test performance.

Preference learning and bonus features are outside the current
frozen implementation scope.

Public deployment and external production verification are the
remaining delivery milestones.

See EVALUATION.md for the detailed evaluation results.
