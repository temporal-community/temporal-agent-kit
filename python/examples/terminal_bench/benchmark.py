"""Docker activities and experiment configuration for the benchmark."""

from __future__ import annotations

import json
import math
import stat
import tomllib
from dataclasses import dataclass
from datetime import timedelta
from itertools import chain
from pathlib import Path, PurePosixPath

from examples.terminal_bench.docker_tools import docker
from examples.terminal_bench.evaluators import VERIFIER_ACTIVITY_TIMEOUT
from examples.terminal_bench.workflow import (
    SOLVE_TIMEOUT,
    BenchmarkTask,
    PreparedTask,
)
from temporal_agent_kit.evals import (
    AgentExperimentInput,
    AgentVariant,
    EvaluatorResult,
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
    "freight-dispatch-shift",
    "mp-checkpoint-consolidation",
    "ontology-kg-querying",
    "production-planning",
    "telecom-entity-resolution",
    "vf2-speedup-networkx",
)
MODELS = ("claude-opus-5-5", "claude-sonnet-5-5")
TASK_QUEUE = "terminal-bench"
# Reserve a minute for the child workflows to start and close.
TRIAL_TIMEOUT = SOLVE_TIMEOUT + VERIFIER_ACTIVITY_TIMEOUT + timedelta(minutes=1)


@dataclass
class Workspace:
    task: Path
    logs: Path
    name: str
    config: dict
    container: str | None = None
    compose: tuple[str, ...] = ()


async def build_image(task: Path, folder: str, timeout: float) -> str:
    tag = f"terminal-bench-local:{REVISION[:12]}-{task.name}-{folder}"
    await docker("build", "--tag", tag, str(task / folder), timeout=timeout)
    return tag


async def start_workspace(workspace: Workspace) -> None:
    config = workspace.config["environment"]
    build_timeout = config["build_timeout_sec"]
    cpus, memory = str(config["cpus"]), f"{config['memory_mb']}m"
    environment = workspace.task / "environment"
    compose_file = environment / "docker-compose.yaml"
    if compose_file.is_file():
        override = workspace.logs / "compose.json"
        override.write_text(
            json.dumps(
                {
                    "services": {
                        "main": {
                            "entrypoint": ["/bin/sleep", "infinity"],
                            "cpus": float(cpus),
                            "mem_limit": memory,
                            "security_opt": ["no-new-privileges:true"],
                        }
                    },
                    "networks": {"default": {"internal": True}},
                }
            )
        )
        workspace.compose = (
            "compose",
            "--project-name",
            workspace.name,
            "--project-directory",
            str(environment),
            "-f",
            str(compose_file),
            "-f",
            str(override),
        )
        await docker(
            *workspace.compose,
            "up",
            "--detach",
            "--build",
            "--wait",
            timeout=build_timeout,
        )
        _, container, _ = await docker(*workspace.compose, "ps", "--quiet", "main")
        workspace.container = container.strip()
        if not workspace.container:
            raise RuntimeError("Docker Compose did not start the task container.")
        return

    image = await build_image(workspace.task, "environment", build_timeout)
    workspace.container = workspace.name
    await docker(
        "run",
        "--detach",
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
        image,
        "infinity",
    )


async def remove_workspace(workspace: Workspace) -> None:
    if workspace.compose:
        await docker(*workspace.compose, "down", "--volumes", check=False)
    elif workspace.container:
        await docker("rm", "--force", workspace.container, check=False)


async def verify_workspace(workspace: Workspace) -> float:
    container = workspace.container
    if container is None:
        raise RuntimeError("The agent workspace did not start.")
    artifacts = workspace.logs / "artifacts"
    artifacts.mkdir()
    for source in workspace.config["artifacts"]:
        target = artifacts / source.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        status, _, error = await docker(
            "cp",
            f"{container}:{source.rstrip('/')}",
            str(target),
            timeout=300,
            check=False,
        )
        if status and "Could not find the file" not in error:
            raise RuntimeError(f"Could not collect {source}: {error.strip()}")

    return await verify_artifacts(workspace, artifacts)


async def verify_artifacts(workspace: Workspace, artifacts: Path) -> float:
    verifier = workspace.config["verifier"]
    resources = workspace.config["environment"] | verifier.get("environment", {})
    image = await build_image(workspace.task, "tests", resources["build_timeout_sec"])
    name = f"{workspace.name}-verifier"
    try:
        await docker(
            "run",
            "--detach",
            "--name",
            name,
            "--network",
            "none",
            "--cpus",
            str(resources["cpus"]),
            "--memory",
            f"{resources['memory_mb']}m",
            "--entrypoint",
            "/bin/sleep",
            image,
            "infinity",
        )
        await docker("exec", name, "mkdir", "-p", "/logs/artifacts", "/logs/verifier")
        for source in workspace.config["artifacts"]:
            destination = PurePosixPath(source)
            if (
                destination.parts[:2] not in (("/", "app"), ("/", "workspace"))
                or ".." in destination.parts
            ):
                raise ValueError(f"Unexpected artifact path: {source}")
            artifact = artifacts / source.lstrip("/")
            if not artifact.exists() and not artifact.is_symlink():
                continue
            for entry in chain((artifact,), artifact.rglob("*")):
                mode = entry.lstat().st_mode
                if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)) or mode & (
                    stat.S_ISUID | stat.S_ISGID
                ):
                    raise ValueError(f"Unexpected artifact file type or mode: {entry}")
            # A collected directory replaces the image's copy, including any stale files.
            if artifact.is_dir():
                await docker("exec", "-w", "/", name, "rm", "-rf", str(destination))
            await docker(
                "exec", "-w", "/", name, "mkdir", "-p", str(destination.parent)
            )
            await docker("cp", str(artifact), f"{name}:{destination}", timeout=300)
        status, out, err = await docker(
            "exec",
            name,
            "bash",
            "/tests/test.sh",
            timeout=verifier["timeout_sec"],
            check=False,
        )
        (workspace.logs / "verifier-stdout.log").write_text(out)
        (workspace.logs / "verifier-stderr.log").write_text(err)
        await docker("cp", f"{name}:/logs/verifier", str(workspace.logs), timeout=300)
    finally:
        await docker("rm", "--force", name, check=False)

    logs = workspace.logs / "verifier"
    reward_json, reward_txt = logs / "reward.json", logs / "reward.txt"
    if reward_json.is_file():
        value = json.loads(reward_json.read_text())["reward"]
    elif reward_txt.is_file():
        value = float(reward_txt.read_text())
    else:
        raise RuntimeError(
            f"Verifier exited with status {status} and produced no reward."
        )
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError(f"Invalid verifier reward: {value!r}")
    return float(value)


class LocalBenchmark:
    def __init__(self, dataset: Path, logs: Path) -> None:
        self.dataset = dataset
        self.logs = logs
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
        workspace = Workspace(
            task,
            logs,
            f"tbench-{turn_id}",
            tomllib.loads((task / "task.toml").read_text()),
        )
        self.workspaces[turn_id] = workspace
        await start_workspace(workspace)
        assert workspace.container is not None
        return PreparedTask(
            container=workspace.container,
            instruction=(task / "instruction.md").read_text(),
        )

    @activity.defn
    async def verify_terminal_bench_task(
        self, turn_id: str, handler_error: str | None
    ) -> EvaluatorResult[float]:
        workspace = self.workspaces.get(turn_id)
        try:
            if handler_error is not None:
                return EvaluatorResult(status="error", reasoning=handler_error)
            if workspace is None:
                return EvaluatorResult(
                    status="error", reasoning="No local trial for this turn."
                )
            reward = await verify_workspace(workspace)
            return EvaluatorResult(status="completed", value=reward)
        finally:
            if workspace is not None:
                await remove_workspace(workspace)
                del self.workspaces[turn_id]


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
        max_concurrency=2,
        trial_timeout_seconds=int(TRIAL_TIMEOUT.total_seconds()),
    )
