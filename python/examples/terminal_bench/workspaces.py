"""Pinned Terminal-Bench task configuration and per-turn Docker workspaces."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import tomllib
from examples.terminal_bench.docker_tools import CONTAINER_START_TIMEOUT_SECONDS, docker
from examples.terminal_bench.sandbox import build_task_image
from examples.terminal_bench.workflow import (
    PREPARE_CODING_WORKSPACE,
    SOLVE_TIMEOUT,
    CodingWorkspace,
)
from temporal_agent_kit.evals import ExperimentTask
from temporalio import activity
from temporalio.exceptions import ApplicationError

REVISION = "4070d6cef56a7d20cb5dc98d5e10ada88a6b9440"
TASKS = (
    "batched-eval-parity",
    "cargo-flight-dispatch",
    "coq-block-bound",
    "distributed-dedup",
    "mp-checkpoint-consolidation",
    "ontology-kg-querying",
    "production-planning",
    "telecom-entity-resolution",
    "vf2-speedup-networkx",
    "wal-recovery-ordering",
)
MODELS = ("claude-opus-5-5", "claude-sonnet-5-5")
TASK_QUEUE = "terminal-bench"
VERIFIER_ACTIVITY_TIMEOUT = timedelta(minutes=100)
# Reserve a minute for the child workflows to start and close.
TRIAL_TIMEOUT = SOLVE_TIMEOUT + VERIFIER_ACTIVITY_TIMEOUT + timedelta(minutes=1)


def load_tasks(dataset: Path, task_ids: list[str]) -> list[ExperimentTask]:
    return [
        ExperimentTask(
            id=task_id,
            input={
                "environment": {"id": task_id, "revision": REVISION},
                "instructions": (
                    dataset / "tasks" / task_id / "instruction.md"
                ).read_text(encoding="utf-8"),
            },
        )
        for task_id in task_ids
    ]


@dataclass
class TaskImages:
    environment: str
    verifier: str


@dataclass
class Workspace:
    logs: Path
    name: str
    config: dict
    images: TaskImages


async def start_workspace(workspace: Workspace, network: str) -> None:
    config = workspace.config["environment"]
    cpus, memory = str(config["cpus"]), f"{config['memory_mb']}m"
    image = await build_task_image(workspace.images.environment)
    await docker(
        "run",
        "--detach",
        "--platform=linux/amd64",
        "--name",
        workspace.name,
        "--network",
        network,
        "--cpus",
        cpus,
        "--memory",
        memory,
        "--security-opt",
        "no-new-privileges:true",
        "--entrypoint",
        "/bin/sleep",
        image,
        "infinity",
        timeout=CONTAINER_START_TIMEOUT_SECONDS,
    )


async def remove_workspace(workspace: Workspace) -> None:
    await docker("rm", "--force", workspace.name, check=False)


class LocalBenchmark:
    def __init__(
        self,
        dataset: Path,
        logs: Path,
        network: str,
        images: dict[str, TaskImages],
    ) -> None:
        self.dataset = dataset
        self.logs = logs
        self.network = network
        self.images = images
        self.workspaces: dict[str, Workspace] = {}

    @activity.defn(name=PREPARE_CODING_WORKSPACE)
    async def prepare_coding_workspace(
        self, turn_id: str, workspace_id: str
    ) -> CodingWorkspace:
        if workspace_id not in self.images:
            raise ApplicationError(f"Unknown benchmark workspace: {workspace_id}")
        task = self.dataset / "tasks" / workspace_id
        logs = self.logs / f"{workspace_id}-{turn_id}"
        logs.mkdir()
        workspace = Workspace(
            logs=logs,
            name=f"tbench-{turn_id}",
            config=tomllib.loads((task / "task.toml").read_text()),
            images=self.images[workspace_id],
        )
        self.workspaces[turn_id] = workspace
        await start_workspace(workspace, self.network)
        return CodingWorkspace(container=workspace.name)


current_benchmark = ContextVar[LocalBenchmark]("current_benchmark")
