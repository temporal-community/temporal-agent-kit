"""An eval suite imported by the Workflow sandbox during integration tests."""

from temporal_agent_kit import agent
from temporal_agent_kit.agent_protocol import MessageHandlerEnd, ToolErrorEvent
from temporal_agent_kit.evals import EvaluatorInput, EvaluatorResult, PassFail
from temporalio import workflow
from temporalio.exceptions import ApplicationError

with workflow.unsafe.imports_passed_through():
    from examples.openai_hello.evaluators import (
        count_failed_tools,
        reply_is_brief,
        total_input_tokens,
    )


@agent.evaluator_defn
async def clear_reply_text(evaluation: EvaluatorInput) -> EvaluatorResult:
    replies = evaluation.events.replies
    for item in replies:
        if isinstance(item.event, MessageHandlerEnd):
            item.event.output["text"] = ""
    return EvaluatorResult(status="completed", value=len(replies))


@agent.evaluator_defn
async def inline_reply_length(evaluation: EvaluatorInput) -> EvaluatorResult:
    assert workflow.unsafe.in_sandbox()
    reply = evaluation.turn_events.source_events.reply_text
    return EvaluatorResult(status="completed", value=len(reply or ""))


@agent.evaluator_defn(pass_fail=True)
async def check_reply_on_tool_success(evaluation: EvaluatorInput) -> EvaluatorResult:
    turn = evaluation.turn_events
    if turn.missing_subagent_turns:
        return EvaluatorResult(status="skipped", reasoning="Missing subagent tool evidence.")
    if turn.of_type(ToolErrorEvent).all:
        raise RuntimeError("Cannot check a reply after a tool error.")
    if not turn.source_events.reply_text:
        return EvaluatorResult(status="skipped", reasoning="No reply.")
    return EvaluatorResult(status="completed", verdict=PassFail.PASS)


@agent.evaluator_defn()
async def invalid_inline_result(evaluation: EvaluatorInput) -> EvaluatorResult:
    result = EvaluatorResult(status="completed", value=42)
    result.status = "skipped"
    return result


@agent.evaluator_defn
async def crashing_inline_evaluator(evaluation: EvaluatorInput) -> EvaluatorResult:
    raise KeyError("text")


@agent.evaluator_defn
async def reported_inline_error(evaluation: EvaluatorInput) -> EvaluatorResult:
    return EvaluatorResult(status="error", reasoning="Could not score inline.")


@agent.activity_evaluator_defn(name="prior_tool_errors")
async def prior_failed_tools(evaluation: EvaluatorInput) -> EvaluatorResult:
    events = evaluation.events
    turn = evaluation.turn_events
    if len(events.replies) == len(turn.replies):
        return EvaluatorResult(status="skipped", reasoning="No earlier replies.")
    all_failures = len(events.of_type(ToolErrorEvent).all)
    target_failures = len(turn.of_type(ToolErrorEvent).all)
    return EvaluatorResult(status="completed", value=all_failures - target_failures)


@agent.evaluator_defn(name="dispatched_prior_tool_errors")
async def dispatch_prior_failed_tools(evaluation: EvaluatorInput) -> EvaluatorResult:
    return await prior_failed_tools(evaluation)


@agent.activity_evaluator_defn
async def unavailable_judge(evaluation: EvaluatorInput) -> EvaluatorResult:
    raise ApplicationError("Judge unavailable.", type="JudgeUnavailable", non_retryable=True)


@agent.activity_evaluator_defn
async def reported_activity_error(evaluation: EvaluatorInput) -> EvaluatorResult:
    return EvaluatorResult(status="error", reasoning="Could not score in the Activity.")


@agent.activity_evaluator_defn(pass_fail=True)
async def reported_check_error(evaluation: EvaluatorInput) -> EvaluatorResult:
    return EvaluatorResult(status="error", reasoning="Judge unavailable.")


@agent.eval_suite_defn
class ReportedCheckEvals:
    evaluators = (reported_check_error,)


@agent.eval_suite_defn
class MetadataOnlyEvals:
    evaluators = (count_failed_tools,)


@agent.eval_suite_defn(name="ScriptedAgentEvals")
class ScriptedAgentEvals:
    evaluators = (
        clear_reply_text,
        inline_reply_length,
        check_reply_on_tool_success,
        count_failed_tools,
        reply_is_brief,
        total_input_tokens,
        prior_failed_tools,
        dispatch_prior_failed_tools,
        invalid_inline_result,
        crashing_inline_evaluator,
        reported_inline_error,
        unavailable_judge,
        reported_activity_error,
    )
