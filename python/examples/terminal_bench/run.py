"""Run a local Claude model comparison on a pinned subset of Terminal-Bench 4.1.0."""

from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from examples.terminal_bench.benchmark import (
    MODELS,
    REVISION,
    TASK_QUEUE,
    TASKS,
    LocalBenchmark,
    build_experiment,
    current_benchmark,
    remove_workspace,
)
from examples.terminal_bench.connection import (
    BenchmarkConnectionHooks,
    BenchmarkConnector,
    anthropic_env,
)
from examples.terminal_bench.docker_tools import docker_exec
from examples.terminal_bench.evaluators import TerminalBenchEvals
from examples.terminal_bench.workflow import TerminalBenchAgent
from temporal_agent_kit.ai_sdks.claude_agent_sdk import ClaudeAgentSDKPlugin
from temporal_agent_kit.evals import (
    AgentExperiment,
    AgentExperimentInput,
    AgentExperimentResult,
)
from temporal_agent_kit.plugin import AgentKitPlugin
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker


async def run_experiment(
    request: AgentExperimentInput, dataset: Path, logs: Path
) -> AgentExperimentResult:
    benchmark = LocalBenchmark(dataset, logs)
    with TemporaryDirectory(prefix="terminal-bench-claude-") as session_root:
        token = current_benchmark.set(benchmark)
        try:
            async with (
                await WorkflowEnvironment.start_local(
                    dev_server_existing_path=os.getenv("TEMPORAL_CLI_PATH")
                    or shutil.which("temporal"),
                    plugins=[
                        AgentKitPlugin(
                            tools=[docker_exec],
                            evaluators=TerminalBenchEvals.evaluators,
                        )
                    ],
                ) as env,
                Worker(
                    env.client,
                    task_queue=TASK_QUEUE,
                    workflows=[AgentExperiment, TerminalBenchAgent, TerminalBenchEvals],
                    plugins=[
                        ClaudeAgentSDKPlugin(
                            connector=BenchmarkConnector(Path(session_root)),
                            connection_hooks=BenchmarkConnectionHooks,
                        )
                    ],
                    activities=[benchmark.prepare_terminal_bench_task],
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
    parser.add_argument("--task", action="append", choices=TASKS)
    parser.add_argument(
        "--model",
        action="append",
        help="Claude model ID for the configured endpoint",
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
    if changes or any(not (dataset / path / "task.toml").is_file() for path in paths):
        parser.error(
            "The selected tasks must be present and match the pinned checkout."
        )

    request = build_experiment(tasks, models)
    if args.plan:
        print(request.model_dump_json(indent=2))
        return

    try:
        anthropic_env()
    except ValueError as exc:
        parser.error(str(exc))

    logs = Path(mkdtemp(prefix="terminal-bench-results-"))
    print(f"Trial logs are in {logs}", file=sys.stderr)
    result = asyncio.run(run_experiment(request, dataset, logs))
    output = args.output or logs / "experiment.json"
    output.write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")
    print(f"Experiment result saved to {output.resolve()}", file=sys.stderr)


if __name__ == "__main__":
    main()
