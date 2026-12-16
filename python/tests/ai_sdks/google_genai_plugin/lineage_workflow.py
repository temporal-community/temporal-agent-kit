import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.workflow import ActivityConfig

from tests.dice.workflow import DiceMatch, Referee, TwoPlayers, instructions, tools_for

with workflow.unsafe.imports_passed_through():
    from google.genai._interactions.types import FunctionCallStep
    from google.genai._interactions.types.function_result_step_param import FunctionResultStepParam

    from temporal_agent_kit import agent
    from temporal_agent_kit.ai_sdks.google_genai_plugin import (
        InteractionConversation,
        function_param,
        google_genai_client,
    )
    from temporal_agent_kit.stream_context import with_scope


class _GeminiDiceMatch(DiceMatch):
    @with_scope()
    async def take_turn(self, player: str, prompt: str) -> str:
        gemini = google_genai_client(
            activity_config=ActivityConfig(start_to_close_timeout=timedelta(minutes=1)),
            runner=self._runner,
        )
        conversation = InteractionConversation()
        conversation.add_user_text(prompt)
        tools = {tool.__name__: tool for tool in tools_for(player)}

        async def run_tool(call: FunctionCallStep) -> FunctionResultStepParam:
            output = await self._runner.run_tool(call.id, tools[call.name], **call.arguments)
            result: FunctionResultStepParam = {
                "type": "function_result",
                "call_id": call.id,
                "name": call.name,
                "result": str(output),
                "is_error": False,
            }
            if call.signature:
                result["signature"] = call.signature

            return result

        while True:
            stream = await gemini.interactions.create(
                model="gemini-3.8-flash",
                input=conversation.steps,
                system_instruction=instructions(player),
                tools=[function_param(tool) for tool in tools.values()],
                stream=True,
            )
            reply = await conversation.read_reply(stream)
            if not reply.function_calls:
                return reply.text

            conversation.add_function_results(
                await asyncio.gather(*(run_tool(call) for call in reply.function_calls))
            )


@agent.defn(name="DiceGame1")
class DiceGame1(_GeminiDiceMatch, TwoPlayers):
    pass


@agent.defn(name="DiceGame2")
class DiceGame2(_GeminiDiceMatch, Referee):
    pass
