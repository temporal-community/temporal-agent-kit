"""Hello-world OpenAI Agents SDK agent with three tools reached over Nexus.

    mcp_servers=[
        nexus_native_mcp_server("demo", "nexus-hello-proxy-endpoint", runner=self._runner),
        nexus_native_mcp_server(
            "demo-nexus", "nexus-hello-demo-endpoint", runner=self._runner
        ),
    ]

For this demo, the tools are:
  - get_fun_fact: a 3rd-party (non-Nexus) MCP server (http://127.0.0.1:8765/mcp),
    exposed as the Nexus service "demo" by the MCP proxy worker (mcp_proxy.py).
  - get_lucky_number: a sync operation of the Nexus service "demo-nexus".
  - get_delayed_lucky_number: a workflow-backed operation of the same service.

The agent only knows about them when listing tools via the MCP protocol.
"""

from __future__ import annotations

from temporalio import workflow
from temporalio.contrib.workflow_streams import WorkflowStream

with workflow.unsafe.imports_passed_through():
    from agents import Agent as OpenAIAgent
    from agents import Runner, TResponseInputItem

    from temporal_agent_kit.ai_sdks.openai_agents.workflow import (
        nexus_native_mcp_server,
    )
    from temporal_agent_kit import agent
    from temporal_agent_kit.agent_protocol import (
        AgentConfig,
        TextMessage,
        TextReply,
        ToolApprovalPolicy,
    )
    from temporal_agent_kit.agent_workflow import AgentWorkflowRunner

TASK_QUEUE = "nexus-hello"
DEFAULT_MODEL = "gpt-6-sol"

SYSTEM_INSTRUCTION = """\
You are a friendly assistant. Answer the user in brief, natural prose.
"""


@agent.defn(name="NexusHelloAgent")
class NexusHelloAgentWorkflow:
    """A conversational agent with three tools reached over Nexus."""

    @agent.init
    def __init__(self, config: AgentConfig) -> None:
        self._runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            # Hello-world default: skip approvals.
            approval_policy_default=ToolApprovalPolicy.always_require_human_approval(),
        )
        self._conversation: list[TResponseInputItem] = []

    @agent.accepts
    async def ask(self, message: TextMessage) -> TextReply:
        """Ask the agent a question; it may use its Nexus-brokered tools to answer."""
        sdk_agent = OpenAIAgent(
            name="NexusHello",
            instructions=SYSTEM_INSTRUCTION,
            model=DEFAULT_MODEL,
            mcp_servers=[
                nexus_native_mcp_server(
                    "demo", "nexus-hello-proxy-endpoint", runner=self._runner
                ),
                nexus_native_mcp_server(
                    "demo-nexus", "nexus-hello-demo-endpoint", runner=self._runner
                ),
            ],
        )
        input_items: list[TResponseInputItem] = [
            *self._conversation,
            {"role": "user", "content": message.text},
        ]

        result = Runner.run_streamed(sdk_agent, input=input_items, context=self._runner)
        async for _ in result.stream_events():
            pass

        self._conversation = result.to_input_list()
        return TextReply(text=str(result.final_output))
