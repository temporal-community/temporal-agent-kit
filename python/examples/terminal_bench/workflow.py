"""Agent workflow for one Terminal-Bench task."""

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
    from examples.terminal_bench.docker_tools import docker_exec
    from pydantic import BaseModel
    from temporal_agent_kit import AgentWorkflowRunner, agent
    from temporal_agent_kit.agent_protocol import AgentConfig, ToolApprovalPolicy
    from temporal_agent_kit.ai_sdks.claude_agent_sdk import AgentKitClaudeSDKClient

SOLVE_TIMEOUT = timedelta(hours=2)


class BenchmarkTask(BaseModel):
    """A task in the pinned Terminal-Bench release."""

    task: str
    revision: str


class ModelVariant(BaseModel):
    model: str


class PreparedTask(BaseModel):
    container: str
    instruction: str
    claude_session_dir: str


class BenchmarkReply(BaseModel):
    """Acknowledgment that the agent finished and the verifier is ready."""

    text: str


@agent.defn
class TerminalBenchAgent:
    @agent.init
    def __init__(self, config: AgentConfig, variant: ModelVariant) -> None:
        self.model = variant.model
        self.runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.allow_tools(
                [docker_exec.__name__]
            ),
        )

    @agent.accepts
    async def solve(self, request: BenchmarkTask) -> BenchmarkReply:
        """Run the model against the selected task's Docker workspace."""
        turn = self.runner.current_stream_context
        assert turn is not None
        try:
            async with asyncio.timeout(SOLVE_TIMEOUT.total_seconds()):
                task = await workflow.execute_activity(
                    "prepare_terminal_bench_task",
                    args=[turn.turn_id, request],
                    result_type=PreparedTask,
                    start_to_close_timeout=SOLVE_TIMEOUT,
                    retry_policy=RetryPolicy(maximum_attempts=1),
                )
                async with AgentKitClaudeSDKClient(
                    ClaudeAgentOptions(
                        model=self.model,
                        system_prompt=(
                            "Complete the user's task in the provided Docker workspace. "
                            "Use docker_exec to inspect and modify files and verify your work."
                        ),
                        tools=[],
                        setting_sources=[],
                        max_turns=60,
                        extra_args={"strict-mcp-config": None},
                        cwd=task.claude_session_dir,
                        env={
                            "ANTHROPIC_API_KEY": "",
                            "CLAUDE_CODE_OAUTH_TOKEN": "",
                            "CLAUDE_CONFIG_DIR": task.claude_session_dir,
                            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                        },
                    ),
                    runner=self.runner,
                    tools=[docker_exec],
                    injections={"container": task.container},
                ) as client:
                    await client.query(task.instruction)
                    async for message in client.receive_response():
                        if isinstance(message, ResultMessage):
                            if message.subtype == "error_max_turns":
                                return BenchmarkReply(text="Reached the 60-turn limit.")
                            if message.is_error:
                                raise ApplicationError(
                                    message.result or message.subtype
                                )
                            return BenchmarkReply(
                                text="The benchmark verifier is ready."
                            )
        except ActivityError as error:
            if is_cancelled_exception(error):
                raise
            raise ApplicationError(str(error.cause or error)) from None
        except TimeoutError:
            raise ApplicationError(
                "The agent exceeded its two-hour solve budget."
            ) from None
        raise ApplicationError("Claude Agent SDK did not return a result.")
