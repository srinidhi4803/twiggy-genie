"""Optional group-specific MCP tools; the nine core tools stay unchanged."""

from typing import Annotated

from mcp.server import MCPServer
from pydantic import Field

from backend.group_orders import service
from backend.group_orders.schemas import GroupApplyResult, GroupOrderRequest, GroupPlan
from backend.mcp.execution import execute_tool
from backend.mcp.tools import mutation, read_only


def register_group_tools(server: MCPServer):
    @server.tool(annotations=read_only(), structured_output=True)
    async def plan_group_order(request: GroupOrderRequest) -> GroupPlan:
        """Plan a complete shared group meal without modifying the cart.

        Use ONLY for explicit group plans with individual participant needs.
        For ordinary orders of multiple servings use the core search/quantity tools.
        Supply unique participant_id labels (not real account identifiers), each
        person's requested food/meal, servings, dietary restrictions, allergens,
        spice and optional INR budget; request.budget is the overall INR cap.
        The shared cart applies the strictest diet and UNION of all exclusions.
        One restaurant and one delivery address; chooses the lowest feasible total.
        by_item splits the exact dishes; equal divides the total in integer paise.
        No plan means do not substitute, weaken restrictions or change the cart.
        BUDGET_APPROVAL_REQUIRED is only a quote, not permission to exceed budget.
        READY: present all allocations, exact shares, total, restaurant and ETA.
        Ask the organizer to agree to STAGING the plan before apply_group_order.
        The opaque group_plan_token is for that tool only; do not display it.
        The plan is NOT a checkout preview or approval; it expires in five minutes.
        An existing nonempty cart must be explicitly reviewed/cleared by the user.
        """
        return await execute_tool(service.plan_group_order, request)

    @server.tool(annotations=mutation(), structured_output=True)
    async def apply_group_order(
        group_plan_token: Annotated[str, Field(min_length=1, max_length=32768)],
    ) -> GroupApplyResult:
        """Stage a previously reviewed group plan in the authenticated empty cart.

        Call only after the organizer agrees to the exact returned allocations and bill.
        Pass the exact group_plan_token; never invent one. Server revalidates the
        current profile, cart, catalogue, prices, restrictions and the exact split
        atomically. A stale, expired, tampered or foreign token cannot stage a cart.
        This only stages the cart; any later edit invalidates the presented split.
        Call preview_order next for checkout and wait for explicit confirmation.
        Existing independent approval above INR 2000 still applies. Never transfer
        money or assert that participants paid; these shares are informational.
        """
        return await execute_tool(service.apply_group_order, group_plan_token)
