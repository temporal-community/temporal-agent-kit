import asyncio
import os
import uuid
from typing import Any

import pytest
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from temporal_agent_kit.agent_client import AgentClient
from temporal_agent_kit.agent_protocol import AgentConfig, AgentEvent
from temporal_agent_kit.plugin import AgentKitPlugin

lineage_mode = pytest.mark.parametrize(
    "live",
    [
        pytest.param(False, id="mock"),
        pytest.param(
            True,
            id="live",
            marks=pytest.mark.skipif(
                os.getenv("DICE_LIVE") != "1", reason="Set DICE_LIVE=1 to call the provider"
            ),
        ),
    ],
)


async def run_lineage_workflow(
    workflow: type, handler: str, text: str, *, plugins: list[Any], live: bool
) -> list[AgentEvent]:
    queue = f"lineage-{uuid.uuid4()}"
    start = WorkflowEnvironment.start_local if live else WorkflowEnvironment.start_time_skipping
    async with await start(plugins=[*plugins, AgentKitPlugin()]) as env:
        async with Worker(env.client, task_queue=queue, workflows=[workflow]):
            async with asyncio.timeout(120 if live else 30):
                handle = await env.client.start_workflow(
                    workflow.run, AgentConfig(), id=queue, task_queue=queue
                )
                stream = await AgentClient(env.client, handle.id).send_message(
                    handler, {"text": text}, on_item=lambda item, _seq: item, timeout=None
                )
                events = []
                async for item in stream:
                    assert isinstance(item, AgentEvent), str(item)
                    events.append(item)

                return events
