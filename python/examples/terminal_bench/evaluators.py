"""Score the files produced by a completed Terminal-Bench agent turn."""

from examples.terminal_bench import workspaces
from temporal_agent_kit import agent
from temporal_agent_kit.agent_protocol import MessageHandlerError
from temporal_agent_kit.evals import Check, EvaluatorInput, EvaluatorResult
from temporalio import workflow
from temporalio.common import RetryPolicy


@agent.activity_evaluator_defn(
    activity_config=workflow.ActivityConfig(
        start_to_close_timeout=workspaces.VERIFIER_ACTIVITY_TIMEOUT,
        retry_policy=RetryPolicy(maximum_attempts=1),
    ),
)
async def terminal_bench_reward(evaluation: EvaluatorInput) -> EvaluatorResult[float]:
    errors = evaluation.turn_events.source_events.of_type(MessageHandlerError).errors
    local = workspaces.current_benchmark.get()
    workspace = local.workspaces.get(evaluation.turn_id)
    try:
        if errors:
            return EvaluatorResult(status="error", reasoning=errors[0])
        if workspace is None:
            return EvaluatorResult(
                status="error", reasoning="No local trial for this turn."
            )
        reward = await workspaces.verify_workspace(workspace)
        return EvaluatorResult(status="completed", value=reward)
    finally:
        if workspace is not None:
            await workspaces.remove_workspace(workspace)
            del local.workspaces[evaluation.turn_id]


@agent.eval_suite_defn
class TerminalBenchEvals:
    checks = (Check(terminal_bench_reward, passes=lambda reward: reward == 1),)
