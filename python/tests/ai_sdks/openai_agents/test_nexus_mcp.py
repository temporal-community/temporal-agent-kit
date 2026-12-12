# ABOUTME: Integration test for NexusMCPServer against a real dev server.
#
# A workflow lists and calls the tools of a `temporalio.nexusmcp` service through the
# OpenAI Agents adapter.
#
# Run with: bazel test //python/tests/ai_sdks/openai_agents:test_nexus_mcp

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator
from typing import Any

import nexusrpc
import nexusrpc.handler
import pytest_asyncio
from pydantic import BaseModel
from temporalio import nexusmcp, workflow
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

with workflow.unsafe.imports_passed_through():
    from temporal_agent_kit.ai_sdks.openai_agents._nexus_mcp import NexusMCPServer

_DEV_SERVER_ARGS = [
    # Endpoint registration is cached; 0s keeps create_nexus_endpoint visible immediately.
    "--dynamic-config-value",
    'system.system.refreshNexusEndpointsMinWait="0s"',
]

# A Nexus handler that raises is retried rather than failed, so an unbounded result() would hang.
_RESULT_TIMEOUT_SECONDS = 30


class EchoInput(BaseModel):
    text: str


class EchoOutput(BaseModel):
    echoed: str


@nexusrpc.service(name="echo-tools")
@nexusmcp.service
class EchoService:
    echo: nexusrpc.Operation[EchoInput, EchoOutput]
    hidden: nexusrpc.Operation[EchoInput, str]


@nexusrpc.handler.service_handler(service=EchoService)
@nexusmcp.service_handler
class EchoServiceHandler:
    @nexusmcp.tool(description="Echo the text back.")
    @nexusrpc.handler.sync_operation
    async def echo(
        self, ctx: nexusrpc.handler.StartOperationContext, input: EchoInput
    ) -> EchoOutput:
        return EchoOutput(echoed=input.text)

    # Not marked with @nexusmcp.tool, so list_tools omits it.
    @nexusrpc.handler.sync_operation
    async def hidden(
        self, ctx: nexusrpc.handler.StartOperationContext, input: EchoInput
    ) -> str:
        return input.text


class CallerOutput(BaseModel):
    name: str
    tool_names: list[str]
    result: dict[str, Any]
    unknown_is_error: bool


@workflow.defn
class CallerWorkflow:
    @workflow.run
    async def run(self, endpoint: str) -> CallerOutput:
        server = NexusMCPServer("echo-tools", endpoint)
        tools = await server.list_tools()
        result = await server.call_tool("echo", {"text": "hi"})
        unknown = await server.call_tool("missing", {})
        return CallerOutput(
            name=server.name,
            tool_names=[tool.name for tool in tools],
            result=result.structured_content or {},
            unknown_is_error=unknown.is_error,
        )


@pytest_asyncio.fixture(scope="module")
async def env() -> AsyncGenerator[WorkflowEnvironment, None]:
    env = await WorkflowEnvironment.start_local(
        data_converter=pydantic_data_converter,
        dev_server_extra_args=_DEV_SERVER_ARGS,
    )
    yield env
    await env.shutdown()


async def test_server_lists_and_calls_nexus_tools(env: WorkflowEnvironment) -> None:
    endpoint_name = f"echo-endpoint-{uuid.uuid4()}"
    nexus_task_queue = f"echo-nexus-{uuid.uuid4()}"
    caller_task_queue = f"caller-{uuid.uuid4()}"
    await env.create_nexus_endpoint(endpoint_name, nexus_task_queue)

    async with Worker(
        env.client,
        task_queue=nexus_task_queue,
        nexus_service_handlers=[EchoServiceHandler()],
    ), Worker(
        env.client,
        task_queue=caller_task_queue,
        workflows=[CallerWorkflow],
    ):
        handle = await env.client.start_workflow(
            CallerWorkflow.run,
            endpoint_name,
            id=f"caller-{uuid.uuid4()}",
            task_queue=caller_task_queue,
        )
        result = await asyncio.wait_for(handle.result(), _RESULT_TIMEOUT_SECONDS)

    assert result.name == "echo-tools"
    assert result.tool_names == ["echo"]
    assert result.result == {"echoed": "hi"}
    assert result.unknown_is_error is True
