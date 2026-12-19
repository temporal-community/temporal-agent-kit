"""Run the Cargo Flight Dispatch dataset task on a local worker with Modal workspaces."""

from __future__ import annotations

import os
import shutil

from pydantic_ai.durable_exec.temporal import AgentPlugin, PydanticAIPlugin
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from examples.terminal_bench.evaluators import CargoFlightDispatchEvals
from examples.terminal_bench.modal_sandbox import SandboxActivities
from examples.terminal_bench.workflow import CODING_AGENT, CodingAgent
from temporal_agent_kit.evals import (
    TRIAL_UUID,
    AgentExperiment,
    AgentExperimentResult,
    AgentVariant,
    DatasetLoader,
    DatasetRef,
    ExperimentBuilder,
    GitHubDatasetLoader,
)
from temporal_agent_kit.evals.agent_experiment import AgentExperimentInput
from temporal_agent_kit.plugin import AgentKitPlugin

CARGO_FLIGHT_DISPATCH = DatasetRef(
    "github://harbor-framework/terminal-bench"
    "@4070d6cef56a7d20cb5dc98d5e10ada88a6b9440/tasks/cargo-flight-dispatch"
)
MODELS = ("claude-opus-5-5", "claude-sonnet-5-5")
TASK_QUEUE = "terminal-bench"


def build_experiment(
    models: tuple[str, ...] = MODELS, *, dataset: DatasetRef = CARGO_FLIGHT_DISPATCH
) -> AgentExperimentInput:
    builder = ExperimentBuilder.from_dataset(
        dataset,
        agent=CodingAgent,
        agent_task_queue=TASK_QUEUE,
        handler=CodingAgent.solve,
        max_concurrency=1,
    )
    for model in models:
        builder.variant(
            AgentVariant(
                id=model,
                start_data={"model": model, "sandbox_id": TRIAL_UUID},
            )
        )
    return builder.build()


async def run_experiment(
    request: AgentExperimentInput, *, loader: DatasetLoader | None = None
) -> AgentExperimentResult:
    if loader is None:
        loader = GitHubDatasetLoader()
    workspace = SandboxActivities(loader)
    async with (
        await WorkflowEnvironment.start_local(
            dev_server_existing_path=os.getenv("TEMPORAL_CLI_PATH")
            or shutil.which("temporal"),
            plugins=[
                PydanticAIPlugin(),
                AgentKitPlugin(
                    dataset_loader=loader,
                    evaluators=CargoFlightDispatchEvals.evaluators,
                ),
            ],
        ) as env,
        Worker(
            env.client,
            task_queue=TASK_QUEUE,
            workflows=[AgentExperiment, CodingAgent, CargoFlightDispatchEvals],
            activities=[workspace.create_trial_sandbox],
            plugins=[AgentPlugin(CODING_AGENT)],
        ),
    ):
        return await env.client.execute_workflow(
            AgentExperiment.run, request, id="terminal-bench", task_queue=TASK_QUEUE
        )
