# Nexus hello agent

This example gives one agent access to three tools through Temporal Nexus. It
uses [`temporalio-nexus-mcp`](https://pypi.org/project/temporalio-nexus-mcp/)
(import path `temporalio.nexusmcp`) on both sides of each Nexus call.

`nexus_native_mcp_server(name, endpoint)` connects the agent to the MCP tools
of one Nexus service. The example uses it for two services:

- `demo-nexus`: a Nexus service whose operations are marked as MCP tools.
- `demo`: an external HTTP MCP server, exposed as a Nexus service by
  `MCPProxyPlugin`.

The complete agent workflow is in [`workflow.py`](workflow.py). It configures
both services in one `Agent`:

```python
mcp_servers = [
    nexus_native_mcp_server("demo", "nexus-hello-proxy-endpoint", runner=self._runner),
    nexus_native_mcp_server(
        "demo-nexus", "nexus-hello-demo-endpoint", runner=self._runner
    ),
]
```

The example provides these tools. The tool name is the Nexus operation name.

| Tool | Implementation | Nexus service |
| --- | --- | --- |
| `get_lucky_number` | Synchronous Nexus operation | `demo-nexus` |
| `get_delayed_lucky_number` | Workflow-backed Nexus operation | `demo-nexus` |
| `get_fun_fact` | External HTTP MCP server | `demo` (MCP proxy) |

## Data flow of the example

The following diagram shows tool discovery and tool calls. It also shows the
workflow that supports the delayed tool.

```mermaid
flowchart LR
    subgraph default_ns[default namespace]
        agent[Agent workflow]
    end

    subgraph native_ns[nexus-mcp-server namespace]
        subgraph native_service[DemoNexusToolsServiceHandler]
            manifest[list_tools synchronous Nexus operation]
            lucky[get_lucky_number synchronous Nexus operation]
            delayed_op[get_delayed_lucky_number workflow-backed Nexus operation]
        end
        delayed_workflow[DelayedLuckyNumberWorkflow]
    end

    subgraph proxy_ns[mcp-proxy namespace]
        proxy_list[list_tools Nexus operation]
        proxy_call[tool Nexus operation]
        activity[Standalone Activity]
    end

    external[External HTTP MCP server]

    agent -->|Nexus: discover tools| manifest
    agent -->|Nexus: call immediate tool| lucky
    agent -->|Nexus: call durable tool| delayed_op
    delayed_op -->|start workflow and return operation result| delayed_workflow

    agent -->|Nexus: discover tools| proxy_list
    agent -->|Nexus: call tool| proxy_call
    proxy_list -->|MCP tools/list| external
    proxy_call -->|start| activity
    activity -->|MCP tools/call| external
```

### Nexus tool service

The agent calls the `demo-nexus` service through `nexus-hello-demo-endpoint`.

`@nexusmcp.service` adds a `list_tools` operation to the service definition.
`@nexusmcp.service_handler` implements it. `list_tools` returns the operations
marked with `@nexusmcp.tool`.

`get_delayed_lucky_number` is a workflow-backed Nexus operation. Its handler
uses the supplied `nexus.TemporalNexusClient` to start `DelayedLuckyNumberWorkflow`
and returns its `nexus.TemporalOperationResult`. The backing workflow uses
`workflow.sleep()` for its durable timer and delivers its result through the
Nexus completion callback.

The complete implementation is in
[`nexus_backed_mcp_server.py`](nexus_backed_mcp_server.py). This reduced excerpt shows
the service, the two tool implementations, and the worker registration:

```python
@nexusrpc.service(name=SERVICE_NAME)
@nexusmcp.service
class DemoNexusToolsService:
    get_lucky_number: nexusrpc.Operation[LuckyNumberInput, str]
    get_delayed_lucky_number: nexusrpc.Operation[
        DelayedLuckyNumberInput, DelayedLuckyNumberOutput
    ]


@nexusrpc.handler.service_handler(service=DemoNexusToolsService)
@nexusmcp.service_handler
class DemoNexusToolsServiceHandler:
    @nexusmcp.tool()
    @nexusrpc.handler.sync_operation
    async def get_lucky_number(
        self, ctx: nexusrpc.handler.StartOperationContext, input: LuckyNumberInput
    ) -> str:
        return f"{input.topic}'s lucky number today is {random.randint(1, 100)}."

    @nexusmcp.tool(title="Get a delayed lucky number")
    @nexus.temporal_operation
    async def get_delayed_lucky_number(
        self,
        client: nexus.TemporalNexusClient,
        input: DelayedLuckyNumberInput,
    ) -> nexus.TemporalOperationResult[DelayedLuckyNumberOutput]:
        return await client.start_workflow(
            DelayedLuckyNumberWorkflow.run,
            input,
            id=f"delayed-lucky-number-{nexus.info().request_id}",
            task_queue=NEXUS_TASK_QUEUE,
        )

worker = Worker(
    client,
    task_queue=NEXUS_TASK_QUEUE,
    workflows=[DelayedLuckyNumberWorkflow],
    nexus_service_handlers=[DemoNexusToolsServiceHandler()],
)
```

The excerpt omits the Pydantic model definitions and the MCP tool annotations.

### External MCP tool

The external server is a standard MCP server. Its complete implementation is
in [`upstream_third_party_mcp_server.py`](upstream_third_party_mcp_server.py):

```python
mcp = MCPServer("demo-tools")

@mcp.tool()
def get_fun_fact(topic: str) -> str:
    facts = [
        f"{topic} was mentioned in a movie script exactly once, allegedly.",
        # Additional demo facts are in upstream_third_party_mcp_server.py.
    ]
    return random.choice(facts)
```

[`mcp_proxy.py`](mcp_proxy.py) runs a worker with `MCPProxyPlugin`. The plugin
exposes the server at `http://127.0.0.1:8765/mcp` as the Nexus service `demo`:

```python
plugin = MCPProxyPlugin(
    options=Options(
        upstreams=[
            Upstream(
                service="demo",
                client_factory=lambda: MCPClient("http://127.0.0.1:8765/mcp"),
            )
        ]
    )
)
worker = Worker(client, task_queue=PROXY_TASK_QUEUE, plugins=[plugin])
```

`list_tools` calls the upstream `tools/list`. Each tool call starts a Standalone
Activity that calls the upstream `tools/call`. A tool without `readOnlyHint` or
`idempotentHint` gets one Activity attempt. See the
[package README](https://pypi.org/project/temporalio-nexus-mcp/) for the
Activity defaults and failure types.

The proxy requires these Temporal dynamic configuration values:

```text
activity.enableStandalone=true
activity.enableCallbacks=true
```

The `just temporal` recipe sets them.

## Files

| File | Purpose |
| --- | --- |
| [`workflow.py`](workflow.py) | Defines the agent workflow and configures both Nexus services. |
| [`worker.py`](worker.py) | Runs the agent worker in the `default` namespace. |
| [`upstream_third_party_mcp_server.py`](upstream_third_party_mcp_server.py) | Runs the external MCP server for `get_fun_fact`. |
| [`mcp_proxy.py`](mcp_proxy.py) | Runs the MCP proxy worker for the `demo` service. |
| [`nexus_backed_mcp_server.py`](nexus_backed_mcp_server.py) | Runs the Nexus tool service and the delayed workflow. |
| [`agents.toml`](agents.toml) | Adds the agent to the example UI. |
| [`justfile`](justfile) | Starts the local services and creates the Nexus resources. |

## Run the example

### Requirements

- Install the Temporal CLI **1.9.1 or later** and add it to `PATH`. `just temporal` recipe sets
  some dynamic configs that are only available on Temporal server versions that 1.9.1+ CLI starts.
- From the repository root, copy `.env.example` to `.env.local`.
- Set `OPENAI_API_KEY` in `.env.local`.
- From the `python/` directory, run `uv sync --extra nexus-mcp` (Temporal Python SDK
  1.38.0 or later).

### Start the services

Change to the example directory:

```sh
cd examples/nexus_hello
```

Run each command in a separate terminal. Run the commands in the listed order.

```sh
just temporal
just setup-nexus
just upstream-third-party-mcp-server
just mcp-proxy
just nexus-backed-mcp-server
just server
just worker
```

`just setup-nexus` creates the three namespaces and two Nexus endpoints. Run it
once for each new Temporal development server. You can run it again if
necessary.

Open <http://localhost:8000>. Select **Nexus Hello**, and start a chat.

The agent waits on its Nexus operation handle when it calls the delayed tool.
