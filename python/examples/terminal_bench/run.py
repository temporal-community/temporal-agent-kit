"""Run a Claude Code agent on a pinned Terminal-Bench 4.1.0 dataset."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from examples.terminal_bench.docker import (
    VERIFIER_ACTIVITY_TIMEOUT,
    DockerClaudeConnector,
    LocalBenchmark,
    TaskImages,
    current_benchmark,
    download_claude_code,
    remove_workspace,
)
from examples.terminal_bench.evaluators import TerminalBenchEvals
from examples.terminal_bench.workflow import SOLVE_TIMEOUT, CodingAgent, CodingTask
from temporal_agent_kit.agent_protocol import AgentMessage
from temporal_agent_kit.ai_sdks.claude_agent_sdk import (
    AgentKitConnectionHooks,
    ClaudeAgentSDKPlugin,
)
from temporal_agent_kit.evals import (
    AgentExperiment,
    AgentExperimentInput,
    AgentExperimentResult,
    AgentVariant,
    ExperimentDataset,
    ExperimentTask,
)
from temporal_agent_kit.plugin import AgentKitPlugin
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

DATASET_DIR = Path(__file__).parent
REVISION = "4070d6cef56a7d20cb5dc98d5e10ada88a6b9440"
MODELS = ("claude-opus-5-5", "claude-sonnet-5-5")
TASK_QUEUE = "terminal-bench"
# Reserve a minute for the child workflows to start and close.
TRIAL_TIMEOUT = SOLVE_TIMEOUT + VERIFIER_ACTIVITY_TIMEOUT + timedelta(minutes=1)
IMAGE_MANIFEST_SHA256 = (
    "8da4fd754635d2971e77f5966ef965459e8ad7af7308aa3db4841342b7da78af"
)


def load_tasks(dataset: Path, task_ids: list[str]) -> list[ExperimentTask]:
    for task_id in task_ids:
        task_dir = dataset / "tasks" / task_id
        for filename in ("instruction.md", "task.toml"):
            if not (task_dir / filename).is_file():
                raise FileNotFoundError(
                    f"Terminal-Bench task file is missing: {task_dir / filename}"
                )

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


def load_task_images(manifest: Path, tasks: list[str]) -> dict[str, TaskImages]:
    data = manifest.read_bytes()
    if sha256(data).hexdigest() != IMAGE_MANIFEST_SHA256:
        raise ValueError("Use the bundled Terminal-Bench v4.1.0 image manifest.")
    entries = {entry["task"]: entry["images"] for entry in json.loads(data)["tasks"]}
    images = {}
    for task in tasks:
        refs = {image["role"]: image["pinned_ref"] for image in entries[task]}
        images[task] = TaskImages(
            environment=refs["environment"], verifier=refs["verifier"]
        )
    return images


def to_coding_message(task: ExperimentTask) -> AgentMessage:
    if task.input is None:
        raise ValueError(f"Missing Terminal-Bench input: {task.id}")
    environment = task.input.get("environment")
    if not isinstance(environment, dict) or environment.get("revision") != REVISION:
        raise ValueError(f"Unpinned Terminal-Bench environment: {task.id}")
    request = CodingTask.model_validate(
        {
            "instructions": task.input.get("instructions"),
            "workspace_id": environment.get("id"),
        }
    )
    return AgentMessage(type="solve", payload=request.model_dump(mode="json"))


def build_experiment(
    tasks: list[ExperimentTask],
    models: list[str],
) -> AgentExperimentInput:
    return AgentExperimentInput(
        agent="CodingAgent",
        agent_task_queue=TASK_QUEUE,
        default_eval_suite="TerminalBenchEvals",
        dataset=ExperimentDataset(id=f"terminal-bench@{REVISION}", tasks=tasks),
        task_adapter=to_coding_message,
        variants=[
            AgentVariant(id=model, start_data={"model": model}) for model in models
        ],
        max_concurrency=1,
        trial_timeout_seconds=int(TRIAL_TIMEOUT.total_seconds()),
    )


async def run_experiment(
    request: AgentExperimentInput,
    dataset: Path,
    logs: Path,
    images: dict[str, TaskImages],
) -> AgentExperimentResult:
    with TemporaryDirectory(prefix="terminal-bench-claude-") as directory:
        claude_binary = Path(directory) / "claude"
        await asyncio.to_thread(download_claude_code, claude_binary)
        benchmark = LocalBenchmark(dataset, logs, images, claude_binary)
        token = current_benchmark.set(benchmark)
        try:
            async with (
                await WorkflowEnvironment.start_local(
                    dev_server_existing_path=os.getenv("TEMPORAL_CLI_PATH")
                    or shutil.which("temporal"),
                    plugins=[
                        AgentKitPlugin(
                            evaluators=TerminalBenchEvals.evaluators,
                        )
                    ],
                ) as env,
                Worker(
                    env.client,
                    task_queue=TASK_QUEUE,
                    workflows=[AgentExperiment, CodingAgent, TerminalBenchEvals],
                    plugins=[
                        ClaudeAgentSDKPlugin(
                            connector=DockerClaudeConnector(),
                            connection_hooks=AgentKitConnectionHooks,
                        )
                    ],
                    activities=[benchmark.prepare_coding_workspace],
                ),
            ):
                return await env.client.execute_workflow(
                    AgentExperiment.run,
                    request,
                    id="terminal-bench",
                    task_queue=TASK_QUEUE,
                )
        finally:
            current_benchmark.reset(token)
            await asyncio.gather(
                *(
                    remove_workspace(workspace)
                    for workspace in benchmark.workspaces.values()
                )
            )
