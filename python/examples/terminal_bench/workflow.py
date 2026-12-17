"""Claude Code agent that works in a provisioned Docker workspace."""

import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.contrib.workflow_streams import WorkflowStream
from temporalio.exceptions import (
    ActivityError,
    ApplicationError,
    is_cancelled_exception,
)

with workflow.unsafe.imports_passed_through():
    from claude_agent_sdk import ClaudeAgentOptions, ResultMessage
    from pydantic import BaseModel
    from temporal_agent_kit import AgentWorkflowRunner, agent
    from temporal_agent_kit.agent_protocol import (
        AgentConfig,
        TextReply,
        ToolApprovalPolicy,
    )
    from temporal_agent_kit.ai_sdks.claude_agent_sdk import AgentKitClaudeSDKClient


PREPARE_CODING_WORKSPACE = "prepare_coding_workspace"
SOLVE_TIMEOUT = timedelta(hours=2)
_CODING_TOOLS = ("Bash", "Read", "Write", "Edit", "Glob", "Grep")


class CodingTask(BaseModel):
    """Instructions and the workspace to prepare for this coding task."""

    instructions: str
    workspace_id: str


class CodingWorkspace(BaseModel):
    container: str


class ModelVariant(BaseModel):
    model: str


@agent.defn
class CodingAgent:
    @agent.init
    def __init__(self, config: AgentConfig, variant: ModelVariant) -> None:
        self.model = variant.model
        self.runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.allow_tools(_CODING_TOOLS),
        )

    @agent.accepts
    async def solve(self, request: CodingTask) -> TextReply:
        """Run the model against the selected task's Docker workspace."""
        turn = self.runner.current_stream_context
        assert turn is not None
        try:
            async with asyncio.timeout(SOLVE_TIMEOUT.total_seconds()):
                workspace = await workflow.execute_activity(
                    PREPARE_CODING_WORKSPACE,
                    args=[turn.turn_id, request.workspace_id],
                    result_type=CodingWorkspace,
                    start_to_close_timeout=SOLVE_TIMEOUT,
                    retry_policy=RetryPolicy(maximum_attempts=1),
                )
                async with AgentKitClaudeSDKClient(
                    ClaudeAgentOptions(
                        model=self.model,
                        system_prompt=(
                            "Complete the user's task in the provided Docker workspace."
                        ),
                        tools=list(_CODING_TOOLS),
                        setting_sources=[],
                        max_turns=60,
                        extra_args={"strict-mcp-config": None},
                        env={"TAK_CLAUDE_CONTAINER": workspace.container},
                    ),
                    runner=self.runner,
                ) as client:
                    await client.query(request.instructions)
                    async for message in client.receive_response():
                        if isinstance(message, ResultMessage):
                            if message.subtype == "error_max_turns":
                                return TextReply(text="Reached the 60-turn limit.")
                            if message.is_error:
                                raise ApplicationError(
                                    message.result or message.subtype
                                )
                            return TextReply(text=message.result or "Task complete.")
        except ActivityError as error:
            if is_cancelled_exception(error):
                raise
            raise ApplicationError(str(error.cause or error)) from None
        except TimeoutError:
            raise ApplicationError(
                "The agent exceeded its two-hour solve budget."
            ) from None
        raise ApplicationError("Claude Agent SDK did not return a result.")
