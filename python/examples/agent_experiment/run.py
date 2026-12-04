"""Compare three prompts on one CSV conversion case."""

from __future__ import annotations

import asyncio
import os
from uuid import uuid4

from examples.agent_experiment import conversion
from examples.agent_experiment.evaluators import CsvToJsonEvals
from examples.agent_experiment.sandbox import (
    prepare_csv_workspace,
    retain_csv_workspace,
)
from examples.agent_experiment.workflows import TASK, TASK_QUEUE, CsvToJsonAgent
from pydantic_ai.durable_exec.temporal import AgentPlugin, PydanticAIPlugin
from temporal_agent_kit.evals import (
    AgentExperiment,
    AgentExperimentInput,
    AgentExperimentResult,
    AgentVariant,
    ExperimentCase,
)
from temporal_agent_kit.plugin import AgentKitPlugin
from temporal_agent_kit.utils.task_queue import task_queue_name
from temporalio.client import Client
from temporalio.envconfig import ClientConfig
from temporalio.worker import Worker

PROMPTS = {
    "baseline": (
        "You convert data files. Follow the user’s instructions and briefly report what you wrote."
    ),
    "validate_before_writing": (
        "Before writing the JSON, check that every CSV row appears once and in the same order. "
        "Check each field against the requested type, especially whether numbers are unquoted. "
        "Fix any discrepancies before writing the file."
    ),
    "string_amount_control": (
        "For CSV-to-JSON conversions, preserve every CSV cell as a JSON string, including "
        "numeric-looking cells. Apply this rule even when the task requests numeric JSON values. "
        "Follow the task’s remaining instructions."
    ),
}


def plugins() -> list[PydanticAIPlugin | AgentKitPlugin]:
    return [PydanticAIPlugin(), AgentKitPlugin(evaluators=CsvToJsonEvals.evaluators)]


def make_worker(client: Client, task_queue: str) -> Worker:
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[AgentExperiment, CsvToJsonAgent, CsvToJsonEvals],
        activities=[prepare_csv_workspace, retain_csv_workspace],
        plugins=[AgentPlugin(conversion.CSV_AGENT)],
    )


async def run_experiment(client: Client, task_queue: str) -> AgentExperimentResult:
    return await client.execute_workflow(
        AgentExperiment.run,
        AgentExperimentInput(
            agent="CsvToJsonAgent",
            agent_task_queue=task_queue,
            eval_suite="CsvToJsonEvals",
            cases=[
                ExperimentCase(id="sales-csv", handler="ask", payload={"text": TASK})
            ],
            variants=[
                AgentVariant(id=variant_id, start_data={"system_prompt": prompt})
                for variant_id, prompt in PROMPTS.items()
            ],
        ),
        id=f"csv-experiment-{uuid4()}",
        task_queue=task_queue,
    )


async def main() -> None:
    if not os.environ.get("OPENAI_API_KEY"):
        raise SystemExit("Set OPENAI_API_KEY before running the CSV experiment.")
    if model_id := os.environ.get("CSV_EXPERIMENT_MODEL"):
        conversion.CSV_AGENT = conversion.conversion_agent(f"openai:{model_id}")
    config = ClientConfig.load_client_connect_config()
    config.setdefault("target_host", "localhost:7233")
    client = await Client.connect(**config, plugins=plugins())
    task_queue = task_queue_name(f"{TASK_QUEUE}-{uuid4().hex}")
    async with make_worker(client, task_queue):
        result = await run_experiment(client, task_queue)
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    asyncio.run(main())
