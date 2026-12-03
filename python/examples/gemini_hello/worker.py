from __future__ import annotations

import asyncio
import os
import sys

from google.genai import Client as GeminiClient
from temporalio.client import Client
from temporalio.envconfig import ClientConfig
from temporalio.worker import Worker

from temporal_agent_kit.ai_sdks.google_genai_plugin import GoogleGenAIPlugin
from temporal_agent_kit.plugin import AgentKitPlugin
from temporal_agent_kit.utils.task_queue import task_queue_name

from examples.gemini_hello.workflow import TASK_QUEUE, GeminiHelloAgentWorkflow


async def main() -> None:
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        sys.exit("error: GEMINI_API_KEY env var not set")

    client = await Client.connect(
        **ClientConfig.load_client_connect_config(),
        plugins=[
            GoogleGenAIPlugin(GeminiClient(api_key=api_key)),
            AgentKitPlugin(),
        ],
    )
    task_queue = task_queue_name(TASK_QUEUE)
    worker = Worker(client, task_queue=task_queue, workflows=[GeminiHelloAgentWorkflow])
    print(f"Gemini hello worker ready: taskQueue={task_queue}", flush=True)
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
