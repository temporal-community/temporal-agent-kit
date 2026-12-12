"""MCP proxy worker for the Nexus-hello example.

`MCPProxyPlugin` exposes the demo 3rd-party MCP server
(upstream_third_party_mcp_server.py) as the Nexus service "demo". Each tool call runs as a Standalone Activity.

Run with (from the repo root):
    uv run --extra nexus-mcp python -m examples.nexus_hello.mcp_proxy
"""

from __future__ import annotations

import asyncio

from mcp import Client as MCPClient
from temporalio.client import Client
from temporalio.envconfig import ClientConfig
from temporalio.nexusmcp.outbound import MCPProxyPlugin, Options, Upstream
from temporalio.worker import Worker

from examples.nexus_hello.upstream_third_party_mcp_server import PORT

# `just setup-nexus` creates this endpoint and maps it to PROXY_TASK_QUEUE on this namespace.
PROXY_ENDPOINT = "nexus-hello-proxy-endpoint"
PROXY_TASK_QUEUE = "nexus-hello-mcp-proxy"
SERVICE_NAME = "demo"
TOOL_SERVER_URL = f"http://127.0.0.1:{PORT}/mcp"


async def main() -> None:
    client = await Client.connect(**ClientConfig.load_client_connect_config())
    plugin = MCPProxyPlugin(
        options=Options(
            upstreams=[
                Upstream(
                    service=SERVICE_NAME,
                    client_factory=lambda: MCPClient(TOOL_SERVER_URL),
                )
            ]
        )
    )
    worker = Worker(client, task_queue=PROXY_TASK_QUEUE, plugins=[plugin])
    print(
        f"MCP proxy ready: endpoint={PROXY_ENDPOINT!r} taskQueue={PROXY_TASK_QUEUE!r} "
        f"service={SERVICE_NAME!r} upstream={TOOL_SERVER_URL}",
        flush=True,
    )
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
