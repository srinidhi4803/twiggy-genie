# System Architecture

## Design

Modular monolith with shared commerce services backed by PostgreSQL.

    External MCP clients -> Authenticated MCP gateway
    Genie agent (planned) -> Authenticated MCP gateway
    Web application (planned) -> REST API

    MCP gateway / REST API
            |
    Shared domain services
            |
    Deterministic commerce guardrails
            |
    PostgreSQL <- Persistent order worker

## Identity

API and MCP token audiences are distinct.
Tokens are stored as hashes and validated per request.
All resources are scoped to the authenticated user.

## Catalogue and ranking

The supplied catalogue is validated before transactional ingestion.
Diet, allergens, location, availability, budget and ETA are enforced
before recommendation ranking.

Raw restaurant descriptions are untrusted data and are excluded from
recommendation tool results.

## Cart

Cart edits are transactional and versioned.
Composite foreign keys enforce single-restaurant cart integrity.
Database locks protect concurrent modifications.

## Checkout

Opaque confirmation IDs expire after five minutes and bind to the
user, cart and exact checkout snapshot.

Placement revalidates the snapshot and applicable restrictions.
Order creation, confirmation consumption and cart clearing execute
in one transaction.

High-value orders require independent approval.

## Order simulator

Order state and next transition time persist in PostgreSQL.
The worker uses row locking and SKIP LOCKED to process due orders.
Missed transitions are recovered after downtime.

Cancellation is permitted before preparation begins.
Lifecycle timings are accelerated for demonstration.

## MCP

The official SDK provides typed schemas and Streamable HTTP.
An ASGI gateway authenticates every HTTP exchange.

Request-local identities are passed into shared commerce services.
Tools execute inside isolated database transactions.

Independent high-value approval is not exposed as an MCP tool.

## Remaining milestones

1. Persistent Genie conversation state and orchestration.
2. LLM integration and explicit consent enforcement.
3. Streaming web UI with live cart and tool activity.
4. End-to-end intent evaluations and deployment.

## Verification

- 92 automated tests
- Live official SDK verification using both protocol generations
- Independent official MCP Inspector verification

## Genie execution boundary

Genie uses the authenticated remote MCP endpoint to execute commerce
tools. PostgreSQL persists conversational context, execution leases,
tool events and checkout authorization.

Mutations are journaled before transmission. Order placement is
handled exclusively by the trusted controller following explicit
user consent.

Interrupted operations are reconciled against committed database
state using transactional locks and cart version fencing. Uncertain
mutations are never automatically retried.

The recovery service will be integrated with the conversation API.

## Conversation API and live event streaming

The agent combines a configurable model provider, bounded tool execution,
authoritative response rendering and persistent conversation state.

HTTP submissions are deduplicated using client-generated request IDs.
A background execution task is independent of the browser's SSE connection.

The frontend subscribes to the persisted turn event journal. Event
sequence IDs support reconnection without repeating commerce operations.
Authorization is checked throughout the event stream.

Expired executions are reconciled before accepting new work. Confirmed
orders are placed by the trusted controller without another LLM call.
