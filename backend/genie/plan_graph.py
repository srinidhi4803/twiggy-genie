from dataclasses import dataclass

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from typing_extensions import TypedDict

from backend.genie.executor import ToolOutcome
from backend.genie.plan_actions import (
    SUPPORTED_ACTIONS,
    PreparedCall,
    RejectedStep,
    receipt_for_call,
)
from backend.genie.plan_state import (
    IntentExecution,
    PendingInteraction,
    complete_step,
    fail_step,
    offer_interaction,
    start_step,
)


@dataclass(frozen=True)
class ExecutedStep:
    step_id: str
    tool: str
    outcome: ToolOutcome


class WorkflowState(TypedDict):
    execution: IntentExecution
    prepared: PreparedCall | None
    results: list[ExecutedStep]


def build_plan_graph(driver, persist):
    async def prepare(state: WorkflowState):
        execution = state["execution"]

        prepared = await driver.prepare(execution)

        if isinstance(prepared, PendingInteraction):
            execution = offer_interaction(execution, prepared)

            await persist(execution)

            return {
                "execution": execution,
                "prepared": None,
            }

        if isinstance(prepared, RejectedStep):
            execution = start_step(
                execution,
                execution.current_step.id,
            )

            execution = fail_step(
                execution,
                code=prepared.code,
                uncertain=False,
            )

            await persist(execution)

            return {
                "execution": execution,
                "prepared": None,
            }

        expected_tool = SUPPORTED_ACTIONS.get(execution.current_step.action.kind)

        if prepared.step_id != execution.current_step.id or prepared.tool != expected_tool:
            raise RuntimeError("Unexpected prepared action")

        return {"prepared": prepared}

    async def execute(state: WorkflowState):
        prepared = state["prepared"]

        if prepared is None:
            raise RuntimeError("No prepared action")

        execution = start_step(
            state["execution"],
            prepared.step_id,
        )

        # Durable RUNNING state must exist before the side effect.
        await persist(execution)

        outcome = await driver.executor.execute(
            prepared.tool,
            prepared.arguments,
        )

        notice = None

        if outcome.ok and prepared.tool == "search_restaurants":
            outcome, notice = await driver.resolve_discovery_result(
                prepared,
                outcome,
                execution,
            )

        results = [
            *state["results"],
            ExecutedStep(
                step_id=prepared.step_id,
                tool=prepared.tool,
                outcome=outcome,
            ),
        ]

        if outcome.ok:
            receipt = receipt_for_call(
                prepared,
                outcome.data,
                notice=notice,
                recommendation_policy=getattr(driver, "recommendation_policy", False),
                requires_selection=(
                    prepared.tool == "search_restaurants"
                    and (
                        notice is not None
                        or execution.current_step.action.kind == "discovery.guided"
                        or (
                            getattr(driver, "recommendation_policy", False)
                            and driver.needs_recommendations(execution)
                        )
                    )
                ),
            )

            interaction = await driver.discovery_interaction(
                execution,
                receipt,
            )

            if isinstance(interaction, RejectedStep):
                execution = fail_step(
                    execution,
                    code=interaction.code,
                    uncertain=False,
                )
            else:
                execution = complete_step(execution, receipt)

                if interaction is not None:
                    execution = offer_interaction(execution, interaction)

        else:
            execution = fail_step(
                execution,
                code=outcome.error_code or "TOOL_FAILED",
                uncertain=outcome.outcome_unknown,
            )

        await persist(execution)

        return {
            "execution": execution,
            "prepared": None,
            "results": results,
        }

    def next_step(state: WorkflowState):
        return "prepare" if state["execution"].status == "READY" else "stop"

    def after_prepare(state: WorkflowState):
        return "execute" if state["prepared"] is not None else "stop"

    graph = StateGraph(WorkflowState)

    graph.add_node("prepare", prepare)
    graph.add_node("execute", execute)

    graph.add_conditional_edges(
        START,
        next_step,
        {"prepare": "prepare", "stop": END},
    )

    graph.add_conditional_edges(
        "prepare",
        after_prepare,
        {"execute": "execute", "stop": END},
    )

    graph.add_conditional_edges(
        "execute",
        next_step,
        {"prepare": "prepare", "stop": END},
    )

    return graph.compile()


async def run_plan(execution, driver, persist):
    # Prevent partial execution of plans containing unsupported actions.
    if execution.status == "READY":
        rejection = driver.validate_support(execution)

        if rejection is not None:
            execution = start_step(
                execution,
                execution.current_step.id,
            )

            execution = fail_step(
                execution,
                code=rejection,
                uncertain=False,
            )

            await persist(execution)

            return {
                "execution": execution,
                "prepared": None,
                "results": [],
            }

        await persist(execution)

    graph = build_plan_graph(driver, persist)

    # Existing database state is authoritative. No competing
    # LangGraph checkpoint store or external tracing is introduced.
    with tracing_context(enabled=False):
        return await graph.ainvoke(
            {
                "execution": execution,
                "prepared": None,
                "results": [],
            },
            config={"recursion_limit": 64},
        )
