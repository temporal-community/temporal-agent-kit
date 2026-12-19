"""Provider-independent setup passed to an agent running a dataset task."""

from datetime import timedelta
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class BuildContextRef(BaseModel):
    """Locate a task's environment files through a loader on the agent worker."""

    dataset_uri: str
    task_id: str


class ComposeSetup(BaseModel):
    """The Compose file relative to the task's build context."""

    file: str


class Healthcheck(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    command: str
    interval_sec: float | None = None
    timeout_sec: float | None = None
    start_period_sec: float | None = None
    start_interval_sec: float | None = None
    retries: int | None = None


class McpServer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    name: str
    transport: Literal["stdio", "sse", "streamable-http", "http"] = "sse"
    url: str | None = None
    headers: dict[str, str] | None = None
    command: str | None = None
    args: list[str] | None = None

    @model_validator(mode="after")
    def validate_transport(self) -> Self:
        if self.transport == "stdio":
            if not self.command:
                raise ValueError("stdio MCP servers require a command")
            if self.headers is not None or self.url is not None:
                raise ValueError("stdio MCP servers cannot specify headers or a URL")
        elif not self.url:
            raise ValueError("HTTP MCP servers require a URL")
        return self


class NetworkPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    allow_internet: bool | None = None
    network_mode: Literal["public", "no-network", "allowlist"] | None = None
    allowed_hosts: list[str] | None = None

    @model_validator(mode="after")
    def validate_network_policy(self) -> Self:
        if self.network_mode is not None and self.allow_internet is not None:
            raise ValueError("Use network_mode or allow_internet")
        if self.network_mode == "allowlist":
            if not self.allowed_hosts:
                raise ValueError("allowlist mode requires allowed_hosts")
        elif self.allowed_hosts is not None:
            raise ValueError("allowed_hosts requires allowlist mode")
        return self


class SandboxSetup(BaseModel):
    """Settings for the agent's sandbox provider."""

    image: str | None = None
    build_context: BuildContextRef | None = None
    compose: ComposeSetup | None = None
    cpus: float | None = None
    memory_mb: int | None = None
    storage_mb: int | None = None
    gpus: int = 0
    gpu_types: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    workdir: str | None = None
    healthcheck: Healthcheck | None = None
    network: NetworkPolicy = Field(default_factory=NetworkPolicy)
    start_timeout: timedelta | None = None
    lifetime: timedelta


class AgentSetup(BaseModel):
    """Settings for the agent SDK after sandbox setup."""

    mcp_servers: list[McpServer] = Field(default_factory=list)
    skills_dir: str | None = None
    timeout: timedelta | None = None


class TaskSetup(BaseModel):
    sandbox: SandboxSetup
    agent: AgentSetup
