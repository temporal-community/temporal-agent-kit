"""Docker workspaces and trial configuration for Terminal-Bench."""

from __future__ import annotations

import tomllib
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from examples.terminal_bench.docker_tools import CONTAINER_START_TIMEOUT_SECONDS, docker
from pydantic import BaseModel
from temporal_agent_kit.evals import (
    AgentExperimentInput,
    AgentVariant,
    ExperimentTask,
)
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
)
MODELS = ("claude-opus-5-5", "claude-sonnet-5-5")
TASK_QUEUE = "terminal-bench"
SOLVE_TIMEOUT = timedelta(hours=2)
VERIFIER_ACTIVITY_TIMEOUT = timedelta(minutes=100)
# Reserve a minute for the child workflows to start and close.
TRIAL_TIMEOUT = SOLVE_TIMEOUT + VERIFIER_ACTIVITY_TIMEOUT + timedelta(minutes=1)


class BenchmarkTask(BaseModel):
    """A task in the pinned Terminal-Bench release."""

    task: str
    revision: str


class PreparedTask(BaseModel):
    container: str
    instruction: str
    claude_session_dir: str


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


async def start_workspace(workspace: Workspace) -> None:
    config = workspace.config["environment"]
    cpus, memory = str(config["cpus"]), f"{config['memory_mb']}m"
    await docker(
        "run",
        "--detach",
        "--platform=linux/amd64",
        "--name",
        workspace.name,
        "--network",
        "none",
        "--cpus",
        cpus,
        "--memory",
        memory,
        "--security-opt",
        "no-new-privileges:true",
        "--entrypoint",
        "/bin/sleep",
        workspace.images.environment,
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
        session_root: Path,
        images: dict[str, TaskImages],
    ) -> None:
        self.dataset = dataset
        self.logs = logs
        self.session_root = session_root
        self.images = images
        self.workspaces: dict[str, Workspace] = {}

    @activity.defn
    async def prepare_terminal_bench_task(
        self, turn_id: str, request: BenchmarkTask
    ) -> PreparedTask:
        if request.revision != REVISION or request.task not in TASKS:
            raise ApplicationError("Unknown Terminal-Bench task or revision")
        task = self.dataset / "tasks" / request.task
        logs = self.logs / f"{request.task}-{turn_id}"
        logs.mkdir()
        session_dir = self.session_root / turn_id
        session_dir.mkdir()
        workspace = Workspace(
            logs=logs,
            name=f"tbench-{turn_id}",
            config=tomllib.loads((task / "task.toml").read_text()),
            images=self.images[request.task],
        )
        self.workspaces[turn_id] = workspace
        await start_workspace(workspace)
        return PreparedTask(
            container=workspace.name,
            instruction=(task / "instruction.md").read_text(),
            claude_session_dir=str(session_dir),
        )


current_benchmark = ContextVar[LocalBenchmark]("current_benchmark")


def build_experiment(tasks: list[str], models: list[str]) -> AgentExperimentInput:
    return AgentExperimentInput(
        agent="TerminalBenchAgent",
        agent_task_queue=TASK_QUEUE,
        eval_suite="TerminalBenchEvals",
        tasks=[
            ExperimentTask(
                id=task,
                handler="solve",
                payload={"task": task, "revision": REVISION},
            )
            for task in tasks
        ],
        variants=[
            AgentVariant(id=model, start_data={"model": model}) for model in models
        ],
        max_concurrency=1,
        trial_timeout_seconds=int(TRIAL_TIMEOUT.total_seconds()),
    )
