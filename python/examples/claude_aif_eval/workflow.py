"""Claude Agent SDK workflow and post-close evaluator for the efficacy slice."""

import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.contrib.workflow_streams import WorkflowStream
from temporalio.exceptions import ApplicationError

with workflow.unsafe.imports_passed_through():
    from claude_agent_sdk import ClaudeAgentOptions, ResultMessage
    from pydantic import BaseModel, ConfigDict
    from temporal_agent_kit import AgentWorkflowRunner, agent
    from temporal_agent_kit.agent_protocol import (
        AgentConfig,
        MessageHandlerError,
        TextMessage,
        TextReply,
        ToolApprovalPolicy,
    )
    from temporal_agent_kit.ai_sdks.claude_agent_sdk import AgentKitClaudeSDKClient
    from temporal_agent_kit.evals import EvaluatorInput, EvaluatorResult

MODEL = "anthropic/claude-sonnet-5-5"
CLAUDE_MODEL = MODEL.removeprefix("anthropic/")
EFFORT = "medium"
PLUGIN_DIR = "/harbor/plugins/claude-temporal-plugin"
CONFIG_DIR = "/tmp/aif-claude"
SETUP_SECONDS = 90
GRADING_OVERHEAD_SECONDS = 120
CLOSE_SECONDS = 30


class TrialSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The only arm-specific override. The task, tools, model and effort are shared.
    skill_command: str | None = None


class GradeRequest(BaseModel):
    agent_id: str
    agent_error: str | None = None


@agent.defn
class ClaudeEfficacyAgent:
    @agent.init
    def __init__(self, config: AgentConfig, settings: TrialSettings) -> None:
        self._runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.allow_inherently_safe(),
        )
        self._settings = settings
        self._client = AgentKitClaudeSDKClient(
            ClaudeAgentOptions(
                cwd="/workspace",
                model=CLAUDE_MODEL,
                effort=EFFORT,
                system_prompt={"type": "preset", "preset": "claude_code"},
                setting_sources=[],
                strict_mcp_config=True,
                permission_mode="bypassPermissions",
                settings='{"permissions":{"deny":["Skill(claude-api)"]}}',
                plugins=[{"type": "local", "path": PLUGIN_DIR}] if settings.skill_command else [],
                env={
                    "CLAUDE_CONFIG_DIR": CONFIG_DIR,
                    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
                    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                    "ENABLE_BACKGROUND_TASKS": "1",
                    "FORCE_AUTO_BACKGROUND_TASKS": "1",
                    "IS_SANDBOX": "1",
                },
            ),
            runner=self._runner,
        )

    @agent.setup
    async def connect(self) -> None:
        self._agent_seconds = await workflow.execute_activity(
            "prepare_trial",
            self._settings,
            result_type=int,
            start_to_close_timeout=timedelta(seconds=SETUP_SECONDS),
            retry_policy=RetryPolicy(maximum_attempts=1),
        )
        await self._client.connect()

    @agent.accepts
    async def solve(self, message: TextMessage) -> TextReply:
        """Apply the benchmark instruction to the trial workspace."""
        prompt = message.text
        if self._settings.skill_command:
            prompt = f"/{self._settings.skill_command}\n\n{prompt}"
        try:
            async with asyncio.timeout(self._agent_seconds):
                await self._client.query(prompt)
                async for response in self._client.receive_response():
                    if isinstance(response, ResultMessage):
                        if response.is_error:
                            raise ApplicationError(
                                "Claude Code returned an error. See the trial transcript."
                            )
                        return TextReply(text=response.result or "")
        except TimeoutError:
            raise ApplicationError(
                f"Agent exceeded its {self._agent_seconds}s time limit."
            ) from None
        raise ApplicationError("Claude Code ended without a result.")

    @agent.teardown
    async def disconnect(self) -> None:
        async with asyncio.timeout(CLOSE_SECONDS):
            await self._client.disconnect()


async def _grade(request: GradeRequest, verifier_seconds: int) -> EvaluatorResult:
    return await workflow.execute_activity(
        "grade_trial",
        request,
        result_type=EvaluatorResult,
        start_to_close_timeout=timedelta(seconds=verifier_seconds + GRADING_OVERHEAD_SECONDS),
        retry_policy=RetryPolicy(maximum_attempts=1),
    )


@agent.evaluator_defn(pass_fail=True)
async def check_workspace(evaluation: EvaluatorInput) -> EvaluatorResult:
    verifier_seconds = evaluation.expected_output
    if not isinstance(verifier_seconds, int):
        raise ApplicationError("Expected verifier time limit in seconds.")
    trial_id = workflow.info().workflow_id.removesuffix("/eval")
    errors = evaluation.turn_events.source_events.of_type(MessageHandlerError).all
    error = errors[0].event.message if errors else None
    return await _grade(
        GradeRequest(agent_id=f"{trial_id}/agent", agent_error=error), verifier_seconds
    )


@agent.eval_suite_defn
class ClaudeEfficacyEvals:
    evaluators = (check_workspace,)


@workflow.defn
class GradeClosedTrial:
    """Collect evidence for a closed agent that produced no evaluable Kit turn."""

    @workflow.run
    async def run(self, request: GradeRequest, verifier_seconds: int) -> EvaluatorResult:
        return await _grade(request, verifier_seconds)
