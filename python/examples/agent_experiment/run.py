"""Run a small experiment against a local Temporal server."""

from __future__ import annotations

import asyncio
from uuid import uuid4

from examples.agent_experiment.workflows import CalculatorAgent, CalculatorEvals
from temporal_agent_kit.evals import (
    AgentExperiment,
    AgentExperimentInput,
    AgentVariant,
    ExperimentCase,
)
from temporal_agent_kit.plugin import AgentKitPlugin
from temporal_agent_kit.utils.task_queue import task_queue_name
from temporalio.client import Client
from temporalio.envconfig import ClientConfig
from temporalio.worker import Worker


async def main() -> None:
    config = ClientConfig.load_client_connect_config()
    config.setdefault("target_host", "localhost:7233")
    client = await Client.connect(
        **config, plugins=[AgentKitPlugin(evaluators=CalculatorEvals.evaluators)]
    )
    task_queue = task_queue_name("agent-experiment")
    request = AgentExperimentInput(
        agent="CalculatorAgent",
        agent_task_queue=task_queue,
        eval_suite="CalculatorEvals",
        cases=[
            ExperimentCase(id="small", handler="add", payload={"left": 2, "right": 3}),
            ExperimentCase(
                id="negative", handler="add", payload={"left": 4, "right": -10}
            ),
        ],
        variants=[
            AgentVariant(id="baseline"),
            AgentVariant(id="offset", start_data={"offset": 1}),
        ],
        repetitions=2,
    )
    async with Worker(
        client,
        task_queue=task_queue,
        workflows=[AgentExperiment, CalculatorAgent, CalculatorEvals],
    ):
        result = await client.execute_workflow(
            AgentExperiment.run,
            request,
            id=f"calculator-experiment-{uuid4()}",
            task_queue=task_queue,
        )
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    asyncio.run(main())
