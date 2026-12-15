"""Expose the MCP tools of a Nexus service to the OpenAI Agents SDK."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agents.mcp import MCPServer
from temporalio import workflow

if TYPE_CHECKING:
    from mcp.types import CallToolResult, GetPromptResult, ListPromptsResult
    from mcp.types import Tool as MCPTool

_INSTALL_MESSAGE = (
    "Nexus-backed MCP support requires the `nexus-mcp` extra: "
    "`pip install 'temporal-agent-kit[nexus-mcp]'`."
)

try:
    with workflow.unsafe.imports_passed_through():
        from temporalio.nexusmcp.workflow import NexusMCPClient, NexusOperationConfig
except ModuleNotFoundError as exc:
    raise RuntimeError(_INSTALL_MESSAGE) from exc


class NexusMCPServer(MCPServer):  # type: ignore[misc]
    """OpenAI Agents MCP server for one Nexus service.

    Delegates ``list_tools`` and ``call_tool`` to ``NexusMCPClient``. Each call is a
    Nexus operation from the workflow, so it replays durably.
    """

    def __init__(
        self,
        service: str,
        endpoint: str,
        *,
        nexus_operation_config: NexusOperationConfig | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._service = service
        self._client = NexusMCPClient(
            service=service,
            endpoint=endpoint,
            nexus_operation_config=nexus_operation_config,
        )

    @property
    def name(self) -> str:
        return self._service

    async def connect(self) -> None:
        """No-op. The server owns no connection."""

    async def cleanup(self) -> None:
        """No-op. The server owns no connection."""

    async def __aenter__(self) -> NexusMCPServer:
        await self.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        await self.cleanup()

    async def list_tools(self, run_context: Any = None, agent: Any = None) -> list[MCPTool]:
        return await self._client.list_tools()

    async def call_tool(
        self, tool_name: str, arguments: dict[str, Any] | None, meta: dict[str, Any] | None = None
    ) -> CallToolResult:
        return await self._client.call_tool(tool_name, arguments)

    async def list_prompts(self) -> ListPromptsResult:
        from mcp import types

        return types.ListPromptsResult(prompts=[])

    async def get_prompt(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> GetPromptResult:
        raise NotImplementedError(f"MCP server {self.name!r} does not support prompts.")
