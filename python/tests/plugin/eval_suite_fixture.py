"""An eval suite imported by the Workflow sandbox during integration tests."""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

with workflow.unsafe.imports_passed_through():
    from examples.openai_hello.evaluators import (
        ContextJudgment,
        count_failed_tools,
        full_context_understanding,
        reply_word_count,
        total_input_tokens,
    )
    from pydantic import BaseModel
    from temporal_agent_kit import agent
    from temporal_agent_kit.agent_protocol import MessageHandlerEnd, ToolErrorEvent
    from temporal_agent_kit.evals import AtMost, Check, EvaluatorInput, EvaluatorResult, EvalSuite, Custom


class ReplyFacts(BaseModel):
    characters: int


@agent.activity_evaluator_defn(
    name="reply_facts",
    activity_config=workflow.ActivityConfig(start_to_close_timeout=timedelta(minutes=8)),
)
async def collect_reply_facts(
    evaluation: EvaluatorInput,
) -> EvaluatorResult[ReplyFacts]:
    reply = evaluation.turn_events.source_events.reply_text or ""
    return EvaluatorResult(status="completed", value=ReplyFacts(characters=len(reply)))


@agent.evaluator_defn
async def clear_reply_text(evaluation: EvaluatorInput) -> EvaluatorResult[int]:
    replies = evaluation.events.replies
    for item in replies:
        if isinstance(item.event, MessageHandlerEnd):
            item.event.output["text"] = ""
    return EvaluatorResult(status="completed", value=len(replies))


@agent.evaluator_defn
async def inline_reply_length(evaluation: EvaluatorInput) -> EvaluatorResult[int]:
    assert workflow.unsafe.in_sandbox()
    reply = evaluation.turn_events.source_events.reply_text
    if not reply:
        return EvaluatorResult(status="skipped", reasoning="No reply.")
    return EvaluatorResult(status="completed", value=len(reply))


@agent.evaluator_defn()
async def invalid_inline_result(evaluation: EvaluatorInput) -> EvaluatorResult[int]:
    result = EvaluatorResult(status="completed", value=42)
    result.status = "skipped"
    return result


@agent.evaluator_defn
async def crashing_inline_evaluator(evaluation: EvaluatorInput) -> EvaluatorResult[int]:
    raise KeyError("text")


@agent.evaluator_defn
async def reported_inline_error(evaluation: EvaluatorInput) -> EvaluatorResult[int]:
    return EvaluatorResult(status="error", reasoning="Could not score inline.")


@agent.activity_evaluator_defn(name="prior_tool_errors")
async def prior_failed_tools(evaluation: EvaluatorInput) -> EvaluatorResult[int]:
    events = evaluation.events
    turn = evaluation.turn_events
    if len(events.replies) == len(turn.replies):
        return EvaluatorResult(status="skipped", reasoning="No earlier replies.")
    all_failures = len(events.of_type(ToolErrorEvent).all)
    target_failures = len(turn.of_type(ToolErrorEvent).all)
    return EvaluatorResult(status="completed", value=all_failures - target_failures)


@agent.evaluator_defn(name="dispatched_prior_tool_errors")
async def dispatch_prior_failed_tools(
    evaluation: EvaluatorInput,
) -> EvaluatorResult[int]:
    return await prior_failed_tools(evaluation)


@agent.activity_evaluator_defn
async def unavailable_judge(evaluation: EvaluatorInput) -> EvaluatorResult[int]:
    raise ApplicationError("Judge unavailable.", type="JudgeUnavailable", non_retryable=True)


@agent.activity_evaluator_defn(
    activity_config=workflow.ActivityConfig(
        start_to_close_timeout=timedelta(minutes=10),
        retry_policy=RetryPolicy(maximum_attempts=1),
    ),
)
async def reported_activity_error(evaluation: EvaluatorInput) -> EvaluatorResult[int]:
    return EvaluatorResult(status="error", reasoning="Could not score in the Activity.")


def _broken_rule(facts: ReplyFacts) -> bool:
    raise ValueError(f"Cannot check a {facts.characters}-character reply.")


@agent.eval_suite_defn
class BrevityAndErrorEvals(EvalSuite):
    checks = (
        Check(reported_activity_error, criterion=AtMost(0)),
        Check(reply_word_count, criterion=AtMost(40)),
    )
    observations = (collect_reply_facts,)


@agent.eval_suite_defn
class LongReplyEvals(EvalSuite):
    checks = (
        Check(reply_word_count, criterion=AtMost(200)),
        Check(collect_reply_facts, criterion=Custom(lambda facts: facts.characters > 0, description="Reply has text")),
    )


@agent.eval_suite_defn
class BrokenRuleEvals(EvalSuite):
    checks = (Check(collect_reply_facts, criterion=Custom(_broken_rule, description="Always raises")),)
    observations = (reply_word_count,)


@agent.eval_suite_defn
class ObservationOnlyEvals(EvalSuite):
    observations = (reply_word_count,)


@agent.eval_suite_defn(name="ScriptedAgentEvals")
class ScriptedAgentEvals(EvalSuite):
    checks = (
        Check(inline_reply_length, criterion=Custom(lambda length: length > 0, description="Reply has text")),
        Check(
            full_context_understanding,
            criterion=Custom(
                lambda value: value is ContextJudgment.PASS,
                description="Judge accepts the reply",
            ),
        ),
        Check(reply_word_count, criterion=AtMost(40)),
    )
    observations = (
        clear_reply_text,
        count_failed_tools,
        total_input_tokens,
        prior_failed_tools,
        dispatch_prior_failed_tools,
        invalid_inline_result,
        crashing_inline_evaluator,
        reported_inline_error,
        unavailable_judge,
    )
