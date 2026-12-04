"""Ask Claude Code to convert a CSV and grade the JSON it writes in Docker."""

import argparse
import asyncio
from pathlib import Path
from uuid import uuid4

from examples.claude_csv_eval.container import (
    DockerClaudeConnector,
    WorkspaceVerifier,
    docker,
)
from examples.claude_csv_eval.verify import EXPECTED_ROWS
from examples.claude_csv_eval.workflow import (
    ClaudeCsvToJsonAgent,
    ClaudeCsvToJsonEvals,
)
from temporal_agent_kit.ai_sdks.claude_agent_sdk import (
    AgentKitConnectionHooks,
    ClaudeAgentSDKPlugin,
)
from temporal_agent_kit.evals import (
    AgentExperiment,
    AgentExperimentInput,
    AgentExperimentResult,
    AgentVariant,
    ExperimentTask,
)
from temporal_agent_kit.plugin import AgentKitPlugin
from temporalio.client import Client
from temporalio.worker import Worker

PROMPT = (
    "Read /workspace/sales.csv. Write /workspace/sales.json as a JSON array "
    "with one object per data row, in input order. Each object must have exactly "
    "two keys: item as a string and amount as a JSON number."
)


async def run(address: str, image: str | None) -> AgentExperimentResult:
    example = Path(__file__).resolve().parent
    if image is None:
        image = (await docker("build", "--quiet", str(example), timeout=600)).strip()

    run_id = uuid4().hex
    queue = container = f"claude-csv-{run_id}"
    client = await Client.connect(
        address, plugins=[AgentKitPlugin(evaluators=ClaudeCsvToJsonEvals.evaluators)]
    )
    await docker(
        "run",
        "--detach",
        "--rm",
        "--name",
        container,
        "--cpus",
        "2",
        "--memory",
        "4096m",
        "--mount",
        f"type=bind,source={example / 'sales.csv'},target=/workspace/sales.csv,readonly",
        image,
        "sleep",
        "600",
    )
    try:
        verifier = WorkspaceVerifier(container)
        async with Worker(
            client,
            task_queue=queue,
            workflows=[AgentExperiment, ClaudeCsvToJsonAgent, ClaudeCsvToJsonEvals],
            activities=[verifier.verify_workspace],
            plugins=[
                ClaudeAgentSDKPlugin(
                    connector=DockerClaudeConnector(container),
                    connection_hooks=AgentKitConnectionHooks,
                ),
            ],
        ):
            return await client.execute_workflow(
                AgentExperiment.run,
                AgentExperimentInput(
                    agent=ClaudeCsvToJsonAgent.__name__,
                    agent_task_queue=queue,
                    eval_suite=ClaudeCsvToJsonEvals.__name__,
                    tasks=[
                        ExperimentTask(
                            id="sales-csv",
                            handler="convert",
                            payload={"text": PROMPT},
                            expected_output=EXPECTED_ROWS,
                        )
                    ],
                    variants=[AgentVariant(id="claude-code")],
                    trial_timeout_seconds=300,
                ),
                id=run_id,
                task_queue=queue,
            )
    finally:
        await docker("rm", "--force", container)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--temporal-address", default="localhost:7233")
    parser.add_argument(
        "--image", help="Use an already-built image with Claude Code and Python."
    )
    args = parser.parse_args()
    result = asyncio.run(run(args.temporal_address, args.image))
    print(result.model_dump_json(indent=2))
    trial = result.trials[0]
    if (
        trial.agent_error
        or trial.eval_error
        or trial.eval_result is None
        or trial.eval_result.verdict == "incomplete"
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
