# System Architecture

## Design principles

- Shared commerce engine behind all client interfaces.
- Deterministic filtering before recommendation ranking.
- Server-side enforcement of dietary and allergen constraints.
- Per-user authentication and resource isolation.
- Transactional checkout with expiring confirmation IDs.
- Evaluation-driven AI agent development.

## Logical components

1. Commerce API and domain services
2. Authenticated MCP server
3. Stateful Genie agent
4. Next.js web application
5. PostgreSQL persistence
6. Persistent order simulation worker
7. Automated evaluation framework

## Required MCP tools

- search_restaurants
- get_menu
- add_to_cart
- view_cart
- preview_order
- place_order
- track_order
- cancel_order

## Required endpoints

- /mcp
- POST /api/eval/token

## Architecture status

Initial design. Detailed schemas and policies will be
finalized after inspecting the supplied challenge dataset.
