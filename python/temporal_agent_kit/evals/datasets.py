"""References and Workflow payloads for worker-loaded experiment datasets."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from temporal_agent_kit.agent_protocol.task_setup import Healthcheck, McpServer, NetworkPolicy, TaskSetup

_LOAD_MANIFEST = "load_experiment_dataset_manifest"
_LOAD_TASK = "load_experiment_dataset_task"
_DEFAULT_PHASE_TIMEOUT = timedelta(minutes=5)
_TRIAL_TIMEOUT_MARGIN = timedelta(seconds=5)

TimeoutSeconds = Annotated[float, Field(ge=0.000001, allow_inf_nan=False)]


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


class Environment(NetworkPolicy):
    """The Harbor environment settings that dataset-backed agents can use."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    docker_image: str | None = None
    build_timeout_sec: TimeoutSeconds | None = None
    cpus: int | float | None = None
    memory_mb: int | None = None
    storage_mb: int | None = None
    env: dict[str, str] | None = None
    workdir: str | None = None
    healthcheck: Healthcheck | None = None
    gpus: int | None = None
    gpu_types: list[str] | None = None
    mcp_servers: list[McpServer] | None = None
    skills_dir: str | None = None


class DatasetHeader(BaseModel):
    """The ordered task IDs and metadata in a dataset reference."""

    name: str
    version: str | None
    default_eval_suite: str | None
    task_ids: list[str]


class TaskSource(BaseModel):
    """Raw task data on the worker, before checking the handler and eval suite."""

    id: str
    instruction: str
    name: str | None = None
    eval_suite: str | None = None
    eval_params: dict[str, JsonValue] | None = None
    tables: dict[str, JsonValue] = Field(default_factory=dict)
    environment_dir: Path | None = None


class DatasetTaskError(ValueError):
    """All folder errors found while reading one task."""

    def __init__(self, task_id: str, problems: list[str]) -> None:
        self.task_id = task_id
        self.problems = tuple(problems)
        super().__init__(f"{task_id}: " + "; ".join(problems))


class DatasetLoader(Protocol):
    """Read one kind of dataset reference on the experiment worker."""

    async def read_dataset(self, ref: DatasetRef) -> DatasetHeader: ...

    async def load_task(self, ref: DatasetRef, task_id: str) -> TaskSource: ...


class _LoadedDatasetTask(BaseModel):
    """The trial's validated inputs without any worker-local files."""

    digest: str
    payload: dict[str, JsonValue]
    eval_suite: str
    eval_params: dict[str, JsonValue] | None = None
    task_setup: TaskSetup
    grading_timeout: timedelta


@dataclass(frozen=True)
class _DatasetTaskRequest:
    """The manifest identity a trial rechecks when it loads its own task."""

    dataset: DatasetInput
    entry: TaskEntry
    default_eval_suite: str | None
