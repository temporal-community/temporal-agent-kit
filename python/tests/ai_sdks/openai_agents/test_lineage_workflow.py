from __future__ import annotations

from collections.abc import AsyncIterator
from itertools import count
from typing import Any
from uuid import uuid4

from agents import Model
from openai.types.responses import (
    Response,
    ResponseCompletedEvent,
    ResponseFunctionCallArgumentsDoneEvent,
    ResponseFunctionToolCall,
    ResponseOutputItem,
    ResponseOutputItemAddedEvent,
    ResponseOutputItemDoneEvent,
    ResponseTextDeltaEvent,
)

from temporal_agent_kit.ai_sdks.openai_agents import (
    ModelActivityParameters,
    OpenAIAgentsPlugin,
    kit_observer_factory,
    stream_to_provider,
)
from temporal_agent_kit.ai_sdks.openai_agents.testing import (
    ResponseBuilders,
    TestModelProvider,
)
from tests.ai_sdks.openai_agents.lineage_workflow import DiceGame1, DiceGame2
from tests.dice.harness import dice_scenarios, run_match


class _DiceModel(Model):
    async def get_response(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError

    async def stream_response(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        items = kwargs["input"] if isinstance(kwargs["input"], list) else []
        results = {
            item["call_id"]: item["output"]
            for item in items
            if item.get("type") == "function_call_output"
        }
        request_id = uuid4().hex
        sequence = count(1)
        output: list[ResponseOutputItem] = []

        if results:
            rolls = {
                item["name"]: results[item["call_id"]]
                for item in items
                if item.get("type") == "function_call"
            }
            text = (
                rolls["roll_die"]
                if "roll_die" in rolls
                else f"Red rolled {rolls['roll_red']}. Blue rolled {rolls['roll_blue']}."
            )
            item = ResponseBuilders.response_output_message(text)
            item.id = f"msg_{request_id}"
            output.append(item)
            yield ResponseTextDeltaEvent(
                type="response.output_text.delta",
                item_id=item.id,
                delta=text,
                output_index=0,
                content_index=0,
                logprobs=[],
                sequence_number=next(sequence),
            )
            yield ResponseOutputItemDoneEvent(
                type="response.output_item.done",
                item=item,
                output_index=0,
                sequence_number=next(sequence),
            )
        else:
            for index, tool in enumerate(kwargs["tools"]):
                call = ResponseFunctionToolCall(
                    type="function_call",
                    id=f"fc_{request_id}_{index}",
                    call_id=f"call_{request_id}_{index}",
                    name=tool.name,
                    arguments="{}",
                    status="completed",
                )
                output.append(call)
                yield ResponseOutputItemAddedEvent(
                    type="response.output_item.added",
                    item=call.model_copy(update={"arguments": "", "status": "in_progress"}),
                    output_index=index,
                    sequence_number=next(sequence),
                )
                yield ResponseFunctionCallArgumentsDoneEvent.model_construct(
                    type="response.function_call_arguments.done",
                    item_id=call.id,
                    name=call.name,
                    arguments=call.arguments,
                    output_index=index,
                    sequence_number=next(sequence),
                )
                yield ResponseOutputItemDoneEvent(
                    type="response.output_item.done",
                    item=call,
                    output_index=index,
                    sequence_number=next(sequence),
                )

        yield ResponseCompletedEvent(
            type="response.completed",
            response=Response(
                id=f"resp_{request_id}",
                created_at=0.0,
                model="dice",
                object="response",
                output=output,
                parallel_tool_calls=len(output) > 1,
                tool_choice="auto",
                tools=[],
            ),
            sequence_number=next(sequence),
        )


@dice_scenarios(DiceGame1, DiceGame2)
async def test_lineage_workflow(live: bool, game: type) -> None:
    plugin = OpenAIAgentsPlugin(
        model_params=ModelActivityParameters(stream_to_provider=stream_to_provider),
        model_provider=None if live else TestModelProvider(_DiceModel()),
        observer_factory=kit_observer_factory,
    )
    await run_match(game, plugins=[plugin], live=live)
