"""Run Pydantic AI locally and execute tools in the trial's Modal sandbox."""

import asyncio
from datetime import timedelta

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.contrib.workflow_streams import WorkflowStream
from temporalio.exceptions import ApplicationError

with workflow.unsafe.imports_passed_through():
    from anthropic import AsyncAnthropic
    from pydantic import BaseModel
    from pydantic_ai import Agent, FunctionToolset, RunContext
    from pydantic_ai.exceptions import UsageLimitExceeded
    from pydantic_ai.models import ModelResolutionContext
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.providers.anthropic import AnthropicProvider
    from pydantic_ai.usage import UsageLimits

    from examples.terminal_bench import modal_sandbox
    from temporal_agent_kit import AgentWorkflowRunner, agent
    from temporal_agent_kit.agent_protocol import (
        AgentConfig,
        TextReply,
        ToolApprovalPolicy,
    )
    from temporal_agent_kit.ai_sdks.pydantic_ai import (
        KitDeps,
        TemporalAgentKitDurability,
    )


class CodingTask(BaseModel):
    """Instructions loaded from the benchmark task."""

    instructions: str


class ModelVariant(BaseModel):
    model: str
    sandbox_id: str


class CodingDeps(KitDeps):
    sandbox_id: str
    workdir: str | None = None


def _resolve_model(
    _ctx: ModelResolutionContext[CodingDeps], model_id: str
) -> AnthropicModel:
    if activity.in_activity():
        client = AsyncAnthropic()
    else:
        # Model selection also runs during Workflow replay. Credentials are used by Activities.
        client = AsyncAnthropic(
            api_key="workflow-placeholder", base_url="https://api.anthropic.com"
        )
    return AnthropicModel(
        model_id.removeprefix("anthropic:"),
        provider=AnthropicProvider(anthropic_client=client),
    )


_WORKSPACE_TOOLS = FunctionToolset[CodingDeps](id="workspace")


@_WORKSPACE_TOOLS.tool
async def run_command(ctx: RunContext[CodingDeps], command: str) -> str:
    """Run a shell command in the task's sandbox."""
    sandbox = await modal_sandbox.get_sandbox(ctx.deps.sandbox_id)
    status, stdout, stderr = await modal_sandbox.run_command(
        sandbox, "/bin/sh", "-c", command, timeout=120, workdir=ctx.deps.workdir
    )
    return f"Exit code: {status}\n{stdout[-20000:]}\n{stderr[-20000:]}"


CODING_AGENT = Agent(
    "anthropic:claude-sonnet-5-5",
    name="terminal-bench-coding",
    deps_type=CodingDeps,
    instructions="Complete the user's task in the provided workspace. Use the shell tool to make and verify changes.",
    toolsets=[_WORKSPACE_TOOLS],
    capabilities=[
        TemporalAgentKitDurability(
            model_resolver=_resolve_model,
            model_activity_config=workflow.ActivityConfig(
                start_to_close_timeout=timedelta(minutes=6),
                heartbeat_timeout=timedelta(minutes=2),
                retry_policy=RetryPolicy(maximum_attempts=2),
            ),
            toolset_activity_config={
                "workspace": workflow.ActivityConfig(
                    start_to_close_timeout=timedelta(minutes=3),
                    retry_policy=RetryPolicy(maximum_attempts=1),
                ),
            },
        ),
    ],
)


@agent.defn
class CodingAgent:
    @agent.init
    def __init__(self, config: AgentConfig, variant: ModelVariant) -> None:
        self.variant = variant
        self.task_setup = config.task_setup
        self.runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.allow_tools(("run_command",)),
        )

    @agent.setup
    async def setup(self) -> None:
        setup = self.task_setup
        if setup is None:
            raise ApplicationError(
                "A dataset task setup is required", non_retryable=True
            )
        if setup.agent.mcp_servers or setup.agent.skills_dir:
            raise ApplicationError(
                "This example does not configure MCP servers or agent skills",
                non_retryable=True,
            )
        await workflow.execute_activity_method(
            modal_sandbox.SandboxActivities.create_trial_sandbox,
            args=[self.variant.sandbox_id, setup.sandbox],
            schedule_to_close_timeout=setup.sandbox.start_timeout
            or modal_sandbox.DEFAULT_START_TIMEOUT,
            retry_policy=RetryPolicy(maximum_attempts=1),
        )

    @agent.accepts
    async def solve(self, request: CodingTask) -> TextReply:
        """Fix the benchmark task in the workspace created during setup."""
        setup = self.task_setup
        assert setup is not None
        timeout = setup.agent.timeout
        try:
            async with asyncio.timeout(
                timeout.total_seconds() if timeout is not None else None
            ):
                result = await CODING_AGENT.run(
                    request.instructions,
                    model=f"anthropic:{self.variant.model}",
                    deps=CodingDeps(
                        runner=self.runner,
                        sandbox_id=self.variant.sandbox_id,
                        workdir=setup.sandbox.workdir,
                    ),
                    usage_limits=UsageLimits(request_limit=60),
                )
                return TextReply(text=str(result.output))
        except UsageLimitExceeded:
            return TextReply(text="Reached the 60-request limit.")
        except TimeoutError:
            return TextReply(text="Reached the task's solve deadline.")
