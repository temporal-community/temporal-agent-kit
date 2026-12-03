from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.contrib.workflow_streams import WorkflowStream
from temporalio.workflow import ActivityConfig

with workflow.unsafe.imports_passed_through():
    from google.genai import types
    from temporal_agent_kit.ai_sdks.google_genai_plugin import google_genai_client
    from temporal_agent_kit import agent
    from temporal_agent_kit.agent_protocol import (
        AgentConfig,
        MidTurn,
        TextMessage,
        TextReply,
        ToolApprovalPolicy,
    )
    from temporal_agent_kit.agent_workflow import AgentWorkflowRunner


TASK_QUEUE = "gemini-hello"
MODEL = "gemini-3.8-flash"

SYSTEM_INSTRUCTION = """\
You are a helpful assistant. You can roll dice with the `roll_dice` tool, search the web with \
Google Search, read URLs the user gives you, and run Python with code execution. Reply in plain \
prose."""


async def roll_dice(sides: int, count: int) -> list[int]:
    """Roll `count` dice with `sides` sides each and return the results."""
    rng = workflow.random()
    return [rng.randint(1, sides) for _ in range(count)]


@agent.defn(name="GeminiHelloAgent")
class GeminiHelloAgentWorkflow:
    @agent.init
    def __init__(self, config: AgentConfig) -> None:
        self._runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.dangerously_skip_all(),
        )
        self._gemini = google_genai_client(
            activity_config=ActivityConfig(start_to_close_timeout=timedelta(minutes=3)),
            runner=self._runner,
        )
        self._chat = self._gemini.chats.create(
            model=MODEL,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_INSTRUCTION,
                tools=[
                    roll_dice,
                    types.Tool(google_search=types.GoogleSearch()),
                    types.Tool(url_context=types.UrlContext()),
                    types.Tool(code_execution=types.ToolCodeExecution()),
                ],
            ),
        )

    @agent.accepts(mid_turn=MidTurn.ENQUEUE)
    async def ask(self, message: TextMessage) -> TextReply:
        """Chat with the assistant. Ask it to roll dice, search the web, read a URL, or run
        some Python."""
        text = []
        async for chunk in await self._chat.send_message_stream(message.text):
            text.append(chunk.text or "")

        return TextReply(text="".join(text))
