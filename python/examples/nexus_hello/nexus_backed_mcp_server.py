"""Demo Nexus service that exposes its operations as MCP tools.

- `@nexusmcp.service` adds the `list_tools` operation to the service definition.
- `@nexusmcp.service_handler` implements `list_tools` from the marked operations.
- `@nexusmcp.tool` marks an operation as a tool. The tool name is the operation name.

Run the worker with (from the repo root):
    uv run --extra nexus-mcp python -m examples.nexus_hello.nexus_backed_mcp_server
"""

from __future__ import annotations

import asyncio
import random

import nexusrpc
import nexusrpc.handler
from mcp.types import ToolAnnotations
from pydantic import BaseModel
from temporalio import nexus, nexusmcp, workflow
from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.envconfig import ClientConfig
from temporalio.worker import Worker

# The Nexus endpoint name this service is reached through. `just setup-nexus` creates it
# and maps it to NEXUS_TASK_QUEUE on this namespace.
NEXUS_ENDPOINT = "nexus-hello-demo-endpoint"
NEXUS_TASK_QUEUE = "nexus-hello-nexus-tools"
SERVICE_NAME = "demo-nexus"


class LuckyNumberInput(BaseModel):
    """Set the topic for a lucky-number request."""

    topic: str


class DelayedLuckyNumberInput(BaseModel):
    """Set the topic and delay for a durable lucky-number request."""

    topic: str
    delay_seconds: float = 5.0


class DelayedLuckyNumberOutput(BaseModel):
    """Contain the result of a durable lucky-number request."""

    message: str


@nexusrpc.service(name=SERVICE_NAME)
@nexusmcp.service
class DemoNexusToolsService:
    get_lucky_number: nexusrpc.Operation[LuckyNumberInput, str]
    get_delayed_lucky_number: nexusrpc.Operation[
        DelayedLuckyNumberInput, DelayedLuckyNumberOutput
    ]


@workflow.defn(sandboxed=False)
class DelayedLuckyNumberWorkflow:
    """Wait with a durable timer before it returns a lucky number."""

    @workflow.run
    async def run(self, input: DelayedLuckyNumberInput) -> DelayedLuckyNumberOutput:
        await workflow.sleep(input.delay_seconds)
        number = workflow.random().randint(1, 100)
        return DelayedLuckyNumberOutput(
            message=f"{input.topic}'s delayed lucky number is {number}."
        )


@nexusrpc.handler.service_handler(service=DemoNexusToolsService)
@nexusmcp.service_handler
class DemoNexusToolsServiceHandler:
    """Expose a sync tool and a workflow-backed tool through Nexus."""

    @nexusmcp.tool()
    @nexusrpc.handler.sync_operation
    async def get_lucky_number(
        self, ctx: nexusrpc.handler.StartOperationContext, input: LuckyNumberInput
    ) -> str:
        """Return a (canned) lucky number for the given topic."""
        return f"{input.topic}'s lucky number today is {random.randint(1, 100)}."

    @nexusmcp.tool(
        title="Get a delayed lucky number",
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
    )
    @nexus.temporal_operation
    async def get_delayed_lucky_number(
        self,
        client: nexus.TemporalNexusClient,
        input: DelayedLuckyNumberInput,
    ) -> nexus.TemporalOperationResult[DelayedLuckyNumberOutput]:
        """Return a lucky number after a durable delay."""
        return await client.start_workflow(
            DelayedLuckyNumberWorkflow.run,
            input,
            id=f"delayed-lucky-number-{nexus.info().request_id}",
            task_queue=NEXUS_TASK_QUEUE,
        )


async def main() -> None:
    connect_config = ClientConfig.load_client_connect_config()
    client = await Client.connect(
        **connect_config, data_converter=pydantic_data_converter
    )

    worker = Worker(
        client,
        task_queue=NEXUS_TASK_QUEUE,
        workflows=[DelayedLuckyNumberWorkflow],
        nexus_service_handlers=[DemoNexusToolsServiceHandler()],
    )
    print(
        f"Demo Nexus tool service ready: endpoint={NEXUS_ENDPOINT!r} "
        f"taskQueue={NEXUS_TASK_QUEUE!r}.",
        flush=True,
    )
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
