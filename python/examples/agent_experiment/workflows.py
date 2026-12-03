"""A deterministic agent and suite for comparing two start-data configurations."""

from __future__ import annotations

from pydantic import BaseModel
from temporal_agent_kit import AgentWorkflowRunner, agent
from temporal_agent_kit.agent_protocol import (
    AgentConfig,
    MessageAccepted,
    ToolApprovalPolicy,
)
from temporal_agent_kit.evals import EvaluatorInput, EvaluatorResult, PassFail
from temporalio.contrib.workflow_streams import WorkflowStream


class CalculatorSettings(BaseModel):
    offset: int


class Addition(BaseModel):
    """Two integers to add."""

    left: int
    right: int


class Answer(BaseModel):
    """The reported sum."""

    total: int


@agent.defn
class CalculatorAgent:
    @agent.init
    def __init__(
        self, config: AgentConfig, data: CalculatorSettings | None = None
    ) -> None:
        self._offset = data.offset if data is not None else 0
        self._runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.allow_tools([]),
        )

    @agent.accepts
    async def add(self, message: Addition) -> Answer:
        """Add two integers using the configured offset."""
        return Answer(total=message.left + message.right + self._offset)


@agent.evaluator_defn(pass_fail=True)
async def correct_total(evaluation: EvaluatorInput) -> EvaluatorResult:
    events = evaluation.turn_events.source_events
    accepted = events.of_type(MessageAccepted).all[0].event
    message = Addition.model_validate(accepted.payload)
    correct = any(
        reply.event.output["total"] == message.left + message.right
        for reply in events.replies
    )
    return EvaluatorResult(
        status="completed",
        value=int(correct),
        verdict=PassFail.PASS if correct else PassFail.FAIL,
    )


@agent.eval_suite_defn
class CalculatorEvals:
    evaluators = (correct_total,)
