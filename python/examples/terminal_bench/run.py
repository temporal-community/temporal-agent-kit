"""Run a Claude Code agent on a pinned Terminal-Bench 4.1.0 dataset."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import mkdtemp

from examples.terminal_bench.docker import (
    VERIFIER_ACTIVITY_TIMEOUT,
    DockerClaudeConnector,
    LocalBenchmark,
    TaskImages,
    current_benchmark,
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
# Reserve a minute for the child workflows to start and close.
TRIAL_TIMEOUT = SOLVE_TIMEOUT + VERIFIER_ACTIVITY_TIMEOUT + timedelta(minutes=1)
IMAGE_MANIFEST_SHA256 = (
    "49a2b9ce70dbbb957f3eaf74c737ccb8c6d68b3167d4ccfb5c58762a9726b289"
)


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


def load_task_images(manifest: Path, tasks: list[str]) -> dict[str, TaskImages]:
    data = manifest.read_bytes()
    if sha256(data).hexdigest() != IMAGE_MANIFEST_SHA256:
        raise ValueError(
            "Use prebuilt-images.json from the Terminal-Bench v4.1.0 release."
        )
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
    benchmark = LocalBenchmark(dataset, logs, images)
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("dataset", type=Path, help="Terminal-Bench v4.1.0 checkout")
    parser.add_argument(
        "--image-manifest",
        type=Path,
        required=True,
        help="Official prebuilt-images.json",
    )
    parser.add_argument("--task", action="append", choices=TASKS)
    parser.add_argument(
        "--model",
        action="append",
        help="Claude API model ID",
    )
    parser.add_argument(
        "--output", type=Path, help="Save the experiment result JSON here"
    )
    parser.add_argument(
        "--plan", action="store_true", help="Print inputs without running"
    )
    args = parser.parse_args()

    dataset = args.dataset.resolve()
    tasks = list(dict.fromkeys(args.task or TASKS))
    models = list(dict.fromkeys(args.model or MODELS))
    git = ["git", "-C", str(dataset)]
    revision = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    if revision != REVISION:
        parser.error(f"Checkout must be at Terminal-Bench v4.1.0 ({REVISION}).")
    paths = [f"tasks/{task}" for task in tasks]
    changes = subprocess.check_output(
        [
            *git,
            "status",
            "--porcelain",
            "--untracked-files=all",
            "--ignored",
            "--",
            *paths,
        ],
        text=True,
    )
    if changes or any(
        not (dataset / path / filename).is_file()
        for path in paths
        for filename in ("task.toml", "instruction.md")
    ):
        parser.error(
            "The selected tasks must be present and match the pinned checkout."
        )

    try:
        images = load_task_images(args.image_manifest, tasks)
        cases = load_tasks(dataset, tasks)
        request = build_experiment(cases, models)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    if args.plan:
        print(request.model_dump_json(indent=2))
        return

    if not os.getenv("ANTHROPIC_API_KEY", "").strip():
        parser.error("Set ANTHROPIC_API_KEY to run the benchmark.")

    logs = Path(mkdtemp(prefix="terminal-bench-results-"))
    print(f"Trial logs are in {logs}", file=sys.stderr)
    result = asyncio.run(run_experiment(request, dataset, logs, images))
    output = args.output or logs / "experiment.json"
    output.write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")
    print(f"Experiment result saved to {output.resolve()}", file=sys.stderr)


if __name__ == "__main__":
    main()
