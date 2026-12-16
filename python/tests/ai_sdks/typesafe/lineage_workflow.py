import asyncio

from temporalio import workflow
from temporalio.contrib.workflow_streams import WorkflowStream

with workflow.unsafe.imports_passed_through():
    from typesafe_sdk import Choice

    from temporal_agent_kit import AgentWorkflowRunner, agent
    from temporal_agent_kit.agent_protocol import AgentConfig, TextMessage, TextReply, ToolApprovalPolicy
    from temporal_agent_kit.ai_sdks.typesafe import KitTypeSafe


@agent.tool_defn(inherently_safe=True)
async def ask_twice(text: str) -> list[str]:
    client = KitTypeSafe(runner=AgentWorkflowRunner.get())
    question = Choice(
        instructions="Is the speaker accepting the invitation?",
        criteria={"yes": "The speaker accepts.", "no": "The speaker declines."},
    )
    results = await asyncio.gather(
        *(client.system_one(reply, {"accepts": question}) for reply in text.splitlines())
    )
    return [result.response.choices["accepts"].choice for result in results]


@agent.defn(name="YesOrNo")
class YesOrNo:
    @agent.init
    def __init__(self, config: AgentConfig) -> None:
        self._runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.dangerously_skip_all(),
        )

    @agent.accepts
    async def ask(self, message: TextMessage) -> TextReply:
        """Check two invitation replies."""
        answers = await self._runner.run_tool("invitation", ask_twice, message.text)
        return TextReply(text=", ".join(answers))
