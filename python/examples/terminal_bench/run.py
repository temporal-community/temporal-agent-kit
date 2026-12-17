"""Run a Claude Code agent on a pinned Terminal-Bench 4.1.0 dataset."""

from __future__ import annotations

import asyncio
import os
import shutil
from datetime import timedelta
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
CARGO_FLIGHT_DISPATCH_IMAGES = TaskImages(
    environment=(
        "harborframework/terminal-bench:"
        "cargo-flight-dispatch-environment-d56b93286a34dcf7"
        "@sha256:1f78d169d5540528f327d437df1c595e478ad658760f9540d0aad3e83a136532"
    ),
    verifier=(
        "harborframework/terminal-bench:"
        "cargo-flight-dispatch-verifier-acb392c4f5a72ea3"
        "@sha256:a9fbfd45edb180294b8a2f17b9c2bb04017e150df6999f9a92a5152c4cc4cfdf"
    ),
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
