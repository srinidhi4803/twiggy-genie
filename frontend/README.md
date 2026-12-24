# Twiggy Genie - Frontend

The Next.js frontend provides the conversational food ordering
workspace for Twiggy Genie.

## Capabilities

- Authentication and customer preference management.
- Persistent conversation history.
- Streaming Genie responses and visible MCP tool activity.
- Restaurant menu and food discovery.
- Live cart and contextual cart interactions.
- Budget approval workflows.
- Checkout confirmation.
- Simulated order history and delivery tracking.

## Technology

Next.js, React and TypeScript.

## Local setup

Requirements:

- Node.js 22.23.4.
- Running Twiggy Genie backend.
- Configured database and Genie model provider.

Copy `.env.example` to `.env.local` and configure:

    BACKEND_URL=http://127.0.0.1:8000
    APP_ORIGIN=http://localhost:3000

From the frontend directory:

    npm ci
    npm run dev

Open http://localhost:3000.

## Frontend architecture

The frontend uses a server-side gateway to communicate with
the authenticated backend and forward streaming responses.

Key integration files:

- `src/components/genie/workspace.tsx`
- `src/components/genie/chat-turn.tsx`
- `src/lib/genie-api.ts`
- `src/lib/genie-contracts.ts`
- `src/lib/use-genie.ts`
- `src/lib/server/routes.ts`

Commerce validation, authorization and persistent state remain
the responsibility of the backend.

Model-provider credentials must remain server-side.

## Verification

    npm run lint
    npm run typecheck
    npm run test
    npm run build

Additional gateway and browser smoke tests are available from
the repository root.

## Related documentation

- [Project README](../README.md)
- [System architecture](../ARCHITECTURE.md)
- [Evaluation report](../EVALUATION.md)

Follow the framework-specific development instructions in
`AGENTS.md`. That file is managed by the Next.js tooling.
