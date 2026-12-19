"""References and Workflow payloads for worker-loaded experiment datasets."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Generic, Literal, Protocol, Self, TypeVar

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

if TYPE_CHECKING:
    from temporal_agent_kit.evals.eval_workflow import EvalSuite
    from temporal_agent_kit.evals.suite_params import EvalSuiteParams

_P = TypeVar("_P", bound="EvalSuiteParams")

_LOAD_MANIFEST = "load_experiment_dataset_manifest"
_LOAD_TASK = "load_experiment_dataset_task"
_PREBUILD_IMAGES = "prebuild_experiment_dataset_images"

IMAGE_PER_TASK_PLACEHOLDER = "__TAK_IMAGE_PER_TASK__"
ENVIRONMENT_PER_TASK_PLACEHOLDER = "__TAK_ENVIRONMENT_PER_TASK__"


class DatasetRef(BaseModel):
    """A worker-readable dataset URI with an optional manifest digest pin."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    uri: str = Field(min_length=1)
    digest: str | None = None

    def __init__(self, uri: str = "", *, digest: str | None = None, **data: Any) -> None:
        super().__init__(uri=uri, digest=digest, **data)


class TaskEntry(BaseModel):
    """A task's identity in the manifest."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    digest: str


class Manifest(BaseModel):
    """The ordered task identities returned by manifest loading."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    version: str | None
    default_eval_suite: str | None
    tasks: list[TaskEntry]
    digest: str


class DatasetSummary(BaseModel):
    """The identity of the dataset an experiment loaded."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ref: DatasetRef
    name: str
    version: str | None
    digest: str


class DatasetInput(BaseModel):
    """Wire configuration for mapping dataset instructions to one agent handler."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ref: DatasetRef
    handler: str = Field(min_length=1)
    instruction_field: str = Field(min_length=1)
    payload_defaults: dict[str, JsonValue] = Field(default_factory=dict)
    payload_schema: dict[str, JsonValue]


class _Healthcheck(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    command: str
    interval_sec: float | None = None
    timeout_sec: float | None = None
    start_period_sec: float | None = None
    start_interval_sec: float | None = None
    retries: int | None = None


class _MCPServer(BaseModel):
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


class Environment(BaseModel):
    """The Harbor environment settings that dataset-backed agents can use."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    docker_image: str | None = None
    build_timeout_sec: float | None = None
    cpus: int | float | None = None
    memory_mb: int | None = None
    storage_mb: int | None = None
    env: dict[str, str] | None = None
    workdir: str | None = None
    healthcheck: _Healthcheck | None = None
    gpus: int | None = None
    gpu_types: list[str] | None = None
    allow_internet: bool | None = None
    mcp_servers: list[_MCPServer] | None = None


@dataclass(frozen=True)
class DatasetSource:
    """The ordered task IDs and metadata in a dataset reference."""

    name: str
    version: str | None
    default_eval_suite: str | None
    task_ids: tuple[str, ...]


@dataclass(frozen=True)
class TaskSource:
    """Raw task data on the worker, before checking the handler and eval suite."""

    id: str
    instruction: str
    eval_suite: str | None = None
    eval_params: dict[str, JsonValue] | None = None
    tables: dict[str, JsonValue] = field(default_factory=dict)
    environment: Path | None = None


class DatasetTaskError(ValueError):
    """All folder errors found while reading one task."""

    def __init__(self, task_id: str, problems: list[str]) -> None:
        self.task_id = task_id
        self.problems = tuple(problems)
        super().__init__(f"{task_id}: " + "; ".join(problems))


class DatasetLoader(Protocol):
    """Read one kind of dataset reference on the experiment worker."""

    async def read_dataset(self, ref: DatasetRef) -> DatasetSource: ...

    async def load_task(self, ref: DatasetRef, task_id: str) -> TaskSource: ...


@dataclass(frozen=True)
class ImageBuildContext:
    """Local environment files passed to an image builder on the worker."""

    root: Path
    compose_file: Path | None = None
    service_contexts: dict[str, Path] = field(default_factory=dict)
    settings: Environment | None = None


class ImageBuilder(Protocol):
    """Find or build an image by its content digest."""

    async def lookup(self, digest: str) -> str | None: ...

    async def build(self, context: ImageBuildContext, digest: str) -> str: ...


@dataclass(frozen=True)
class _Task(Generic[_P]):
    """A checked task on the worker."""

    id: str
    digest: str
    payload: dict[str, JsonValue]
    eval_suite: type[EvalSuite[_P]]
    eval_params: _P
    environment: Environment | None = None
    build_context: ImageBuildContext | None = None
    image_digest: str | None = None


class _LoadedDatasetTask(BaseModel):
    """The trial's validated inputs without any worker-local files."""

    payload: dict[str, JsonValue]
    eval_suite: str
    eval_params: dict[str, JsonValue] | None = None
    environment: dict[str, JsonValue] | None = None


@dataclass(frozen=True)
class _PrebuildImagesRequest:
    ref: DatasetRef
    manifest: Manifest


@dataclass(frozen=True)
class _DatasetTaskRequest:
    """The manifest identity a trial rechecks when it loads its own task."""

    dataset: DatasetInput
    entry: TaskEntry
    default_eval_suite: str | None
