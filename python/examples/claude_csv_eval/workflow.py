"""Run a Claude Code CSV conversion and evaluate its workspace after it closes."""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.contrib.workflow_streams import WorkflowStream
from temporalio.exceptions import ApplicationError

with workflow.unsafe.imports_passed_through():
    from claude_agent_sdk import ClaudeAgentOptions, ResultMessage
    from temporal_agent_kit import AgentWorkflowRunner, agent
    from temporal_agent_kit.agent_protocol import (
        AgentConfig,
        TextMessage,
        TextReply,
        ToolApprovalPolicy,
    )
    from temporal_agent_kit.ai_sdks.claude_agent_sdk import AgentKitClaudeSDKClient
    from temporal_agent_kit.evals import EvaluatorInput, EvaluatorResult


@agent.defn
class ClaudeCsvToJsonAgent:
    @agent.init
    def __init__(self, config: AgentConfig) -> None:
        self._runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.allow_inherently_safe(),
        )
        self._client = AgentKitClaudeSDKClient(
            ClaudeAgentOptions(
                cwd="/workspace",
                model="sonnet",
                setting_sources=[],
                tools=["Read", "Write"],
                allowed_tools=["Read", "Write"],
                env={"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"},
            ),
            runner=self._runner,
        )

    @agent.setup
    async def connect(self) -> None:
        await self._client.connect()

    @agent.accepts
    async def convert(self, message: TextMessage) -> TextReply:
        """Ask Claude Code to convert the CSV in the workspace."""
        await self._client.query(message.text)
        async for response in self._client.receive_response():
            if isinstance(response, ResultMessage):
                if response.is_error:
                    raise ApplicationError(
                        response.result or "Claude Code returned an error."
                    )
                return TextReply(text=response.result or "")
        raise ApplicationError("Claude Code ended without a result.")

    @agent.teardown
    async def disconnect(self) -> None:
        await self._client.disconnect()


@agent.evaluator_defn(pass_fail=True)
async def check_json_rows(evaluation: EvaluatorInput) -> EvaluatorResult:
    if not isinstance(evaluation.expected_output, list):
        return EvaluatorResult(
            status="error", reasoning="The task must supply the expected JSON rows."
        )
    return await workflow.execute_activity(
        "verify_workspace",
        evaluation.expected_output,
        result_type=EvaluatorResult,
        start_to_close_timeout=timedelta(seconds=45),
        retry_policy=RetryPolicy(maximum_attempts=1),
    )


@agent.eval_suite_defn
class ClaudeCsvToJsonEvals:
    evaluators = (check_json_rows,)
