"""Run the CSV conversion agent in a Docker workspace."""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.contrib.workflow_streams import WorkflowStream

with workflow.unsafe.imports_passed_through():
    from examples.agent_experiment.conversion import CSV_AGENT
    from examples.agent_experiment.sandbox import (
        prepare_csv_workspace,
        retain_csv_workspace,
        workspace_ref,
    )
    from pydantic import BaseModel
    from temporal_agent_kit import agent
    from temporal_agent_kit.agent_protocol import (
        AgentConfig,
        MessageContext,
        TextMessage,
        TextReply,
        ToolApprovalPolicy,
    )
    from temporal_agent_kit.agent_workflow import AgentWorkflowRunner, Injected
    from temporal_agent_kit.ai_sdks.pydantic_ai import KitDeps

TASK_QUEUE = "agent-experiment"
TASK = (
    "Read /workspace/sales.csv. Write /workspace/sales.json as a JSON array "
    "with one object per data row, in input order. Each object must have exactly "
    "two keys: item as a string and amount as a JSON number."
)
_WORKSPACE_TIMEOUT = timedelta(minutes=1)
_WORKSPACE_RETRY = RetryPolicy(maximum_attempts=3)


class CsvSettings(BaseModel):
    system_prompt: str


@agent.defn(name="CsvToJsonAgent")
class CsvToJsonAgent:
    @agent.init
    def __init__(self, config: AgentConfig, data: CsvSettings) -> None:
        self._system_prompt = data.system_prompt
        self._runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.allow_tools([]),
        )

    @agent.accepts
    async def ask(
        self, message: TextMessage, ctx: Injected[MessageContext]
    ) -> TextReply:
        """Convert sales.csv in the selected turn's Docker workspace."""
        await workflow.execute_activity(
            prepare_csv_workspace,
            ctx.turn_id,
            start_to_close_timeout=_WORKSPACE_TIMEOUT,
            retry_policy=_WORKSPACE_RETRY,
        )
        try:
            result = await CSV_AGENT.run(
                message.text,
                deps=KitDeps(runner=self._runner),
                instructions=self._system_prompt,
                workspace=workspace_ref(ctx.turn_id),
            )
        finally:
            await workflow.execute_activity(
                retain_csv_workspace,
                ctx.turn_id,
                start_to_close_timeout=_WORKSPACE_TIMEOUT,
                retry_policy=_WORKSPACE_RETRY,
            )
        return TextReply(text=result.output)
