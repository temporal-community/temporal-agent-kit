from datetime import timedelta

from temporalio import workflow
from temporalio.contrib.workflow_streams import WorkflowStream
from temporalio.workflow import ActivityConfig

with workflow.unsafe.imports_passed_through():
    from temporal_agent_kit.ai_sdks.google_genai_plugin import (
        InteractionConversation,
        google_genai_client,
    )
    from temporal_agent_kit import agent
    from temporal_agent_kit.agent_protocol import (
        AgentConfig,
        MidTurn,
        TextMessage,
        TextReply,
    )
    from temporal_agent_kit.agent_workflow import AgentWorkflowRunner


TASK_QUEUE = "gemini-hello"
MODEL = "gemini-3.8-flash"


@agent.defn(name="GeminiHelloAgent")
class GeminiHelloAgentWorkflow:
    @agent.init
    def __init__(self, config: AgentConfig) -> None:
        self._runner = AgentWorkflowRunner(config, stream=WorkflowStream())
        self._gemini = google_genai_client(
            activity_config=ActivityConfig(start_to_close_timeout=timedelta(minutes=3)),
            runner=self._runner,
        )
        self._conversation = InteractionConversation()

    @agent.accepts(mid_turn=MidTurn.ENQUEUE)
    @agent.react_loop()
    async def ask(self, message: TextMessage) -> TextReply:
        """Say hello or ask Gemini a question."""
        self._conversation.add_user_text(message.text)
        stream = await self._gemini.interactions.create(
            model=MODEL,
            input=self._conversation.steps,
            stream=True,
        )
        reply = await self._conversation.read_reply(stream)
        return TextReply(text=reply.text)
