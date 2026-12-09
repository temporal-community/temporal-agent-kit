"""Score the files produced by a completed Terminal-Bench agent turn."""

from datetime import timedelta

from temporal_agent_kit import agent
from temporal_agent_kit.agent_protocol import MessageHandlerError
from temporal_agent_kit.evals import Check, EvaluatorInput, EvaluatorResult
from temporalio import workflow
from temporalio.common import RetryPolicy

VERIFIER_ACTIVITY_TIMEOUT = timedelta(minutes=100)


@agent.evaluator_defn
async def terminal_bench_reward(evaluation: EvaluatorInput) -> EvaluatorResult[float]:
    error = next(
        (
            item.event.message
            for item in evaluation.turn_events.source_events.all
            if isinstance(item.event, MessageHandlerError)
        ),
        None,
    )
    return await workflow.execute_activity(
        "verify_terminal_bench_task",
        args=[evaluation.turn_id, error],
        result_type=EvaluatorResult[float],
        start_to_close_timeout=VERIFIER_ACTIVITY_TIMEOUT,
        retry_policy=RetryPolicy(maximum_attempts=1),
    )


@agent.eval_suite_defn
class TerminalBenchEvals:
    checks = (Check(terminal_bench_reward, passes=lambda reward: reward == 1),)
