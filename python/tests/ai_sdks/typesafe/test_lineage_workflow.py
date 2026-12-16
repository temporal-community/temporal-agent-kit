import asyncio
import json

import httpx2
from temporalio.typesafe import TypeSafePlugin
from typesafe_sdk import AsyncTypeSafeClient, RetryPolicy

from temporal_agent_kit.agent_protocol import (
    MessageHandlerEnd,
    ModelInteractionEnded,
    ModelInteractionStarted,
    TextReply,
    Tool,
    ToolEndEvent,
    ToolRequested,
    ToolStartEvent,
)
from tests.ai_sdks.integration_helpers.lineage import lineage_mode, run_lineage_workflow
from tests.ai_sdks.typesafe.lineage_workflow import YesOrNo


@lineage_mode
async def test_lineage_workflow(live: bool) -> None:
    replies = {"I'll be there!": "yes", "Sorry, I can't make it.": "no"}
    ready = asyncio.Barrier(2)

    async def respond(request):
        answer = replies[json.loads(request.content)["state"]]
        await ready.wait()
        return httpx2.Response(
            200,
            json={
                "model": "jev-1.0",
                "usage": {"input_tokens": 10, "output_tokens": 1},
                "answers": {
                    "accepts": {
                        "type": "choice",
                        "choice": answer,
                        "confidence": 1.0,
                        "probabilities": {"yes": float(answer == "yes"), "no": float(answer == "no")},
                    }
                },
            },
        )

    options = {} if live else {"api_key": "fake", "transport": httpx2.MockTransport(respond)}
    async with AsyncTypeSafeClient(retry=RetryPolicy(max_retries=0), **options) as provider:
        trace = await run_lineage_workflow(
            YesOrNo, "ask", "\n".join(replies), plugins=[TypeSafePlugin(provider)], live=live
        )

    events = [item.event for item in trace]
    assert not any(isinstance(e, ToolRequested) for e in events)
    (tool,) = [e for e in events if isinstance(e, ToolStartEvent)]
    (result,) = [e for e in events if isinstance(e, ToolEndEvent)]
    (reply,) = [e for e in events if isinstance(e, MessageHandlerEnd)]
    assert tool.parent is None
    assert tool.tool_id == result.tool_id == "invitation"
    assert result.tool_output == ["yes", "no"]
    assert TextReply.model_validate(reply.output).text == "yes, no"

    starts = [e for e in events if isinstance(e, ModelInteractionStarted)]
    ends = [e for e in events if isinstance(e, ModelInteractionEnded)]
    ids = {e.model_interaction_id for e in starts}
    assert len(starts) == len(ends) == len(ids) == 2
    assert all(e.parent == Tool(tool_id=tool.tool_id) for e in starts)
    assert {e.model_interaction_id for e in ends} == ids
    assert events[events.index(tool) + 1 : events.index(result)] == [*starts, *ends]
