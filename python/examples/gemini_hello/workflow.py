import asyncio
import json
from datetime import timedelta

from temporalio import workflow
from temporalio.contrib.workflow_streams import WorkflowStream
from temporalio.workflow import ActivityConfig

with workflow.unsafe.imports_passed_through():
    from google.genai._interactions.types import FunctionCallStep, ToolParam
    from google.genai._interactions.types.function_result_step_param import (
        FunctionResultStepParam,
    )
    from temporal_agent_kit.ai_sdks.google_genai_plugin import (
        InteractionConversation,
        function_param,
        google_genai_client,
    )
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
You are a helpful assistant. You can roll dice with the `roll_dice` tool, run Python with \
code execution, and search the web with Google Search. Reply in plain prose."""


@agent.tool_defn(inherently_safe=True)
async def roll_dice(sides: int, count: int) -> list[int]:
    """Roll `count` dice with `sides` sides each and return the results."""
    rng = workflow.random()
    return [rng.randint(1, sides) for _ in range(count)]


TOOLS = {roll_dice.__name__: roll_dice}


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
        self._conversation = InteractionConversation()
        self._tools: list[ToolParam] = [function_param(tool) for tool in TOOLS.values()]
        self._tools.append({"type": "code_execution"})
        self._tools.append({"type": "google_search"})

    @agent.accepts(mid_turn=MidTurn.ENQUEUE)
    async def ask(self, message: TextMessage) -> TextReply:
        """Chat with the assistant. Ask it to roll dice, run some Python, or search the web."""
        self._conversation.add_user_text(message.text)

        while True:
            stream = await self._gemini.interactions.create(
                model=MODEL,
                input=self._conversation.steps,
                system_instruction=SYSTEM_INSTRUCTION,
                tools=self._tools,
                generation_config={"thinking_summaries": "auto"},
                stream=True,
            )
            reply = await self._conversation.read_reply(stream)
            if not reply.function_calls:
                return TextReply(text=reply.text)

            self._conversation.add_function_results(
                await asyncio.gather(*(self._run_tool(call) for call in reply.function_calls))
            )

    async def _run_tool(self, call: FunctionCallStep) -> FunctionResultStepParam:
        try:
            tool = TOOLS[call.name]
            result = json.dumps(
                await self._runner.run_tool(call.id, tool, injections=None, **call.arguments)
            )
            is_error = False
        except Exception as e:
            result = str(e)
            is_error = True

        response: FunctionResultStepParam = {
            "type": "function_result",
            "call_id": call.id,
            "name": call.name,
            "result": result,
            "is_error": is_error,
        }
        if call.signature:
            response["signature"] = call.signature

        return response
