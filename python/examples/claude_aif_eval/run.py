"""Run the one-task AIF v0-sonnet-medium lift experiment on a local dev server."""

import argparse
import asyncio
import json
import math
import os
import subprocess
import tomllib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from examples.claude_aif_eval.container import TrialContainers
from examples.claude_aif_eval.model import ModelEndpoint
from examples.claude_aif_eval.workflow import (
    CLOSE_SECONDS,
    EFFORT,
    GRADING_OVERHEAD_SECONDS,
    MODEL,
    SETUP_SECONDS,
    ClaudeEfficacyAgent,
    ClaudeEfficacyEvals,
    GradeClosedTrial,
    GradeRequest,
    TrialSettings,
)
from examples.claude_csv_eval.container import docker
from temporal_agent_kit.ai_sdks.claude_agent_sdk import ClaudeAgentSDKPlugin
from temporal_agent_kit.evals import (
    AgentExperiment,
    AgentExperimentInput,
    AgentVariant,
    ExperimentTask,
)
from temporal_agent_kit.plugin import AgentKitPlugin
from temporalio.client import Client
from temporalio.worker import Worker

AIF_SHA = "b82a37a88766520e7f299b128e4877685d7fc504"
PLUGIN_SHA = "51bf87dafed0851eb2a679cd92773044841f14c7"
EXPERIMENT = "v0-sonnet-medium"
DATASET = "temporal-developer-efficacy"
TASK = "fieldcase-parts-release"
BASE_IMAGE = "us-central1-docker.pkg.dev/ai-agents-evaluations/skill-evals-tasks/task-base:v5"
FULL_REPETITIONS = 10


def _check_checkout(path: Path, sha: str) -> None:
    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()

    if Path(git("rev-parse", "--show-toplevel")) != path or git("rev-parse", "HEAD") != sha:
        raise ValueError(f"Expected {path} at {sha}.")
    if git("status", "--porcelain", "--untracked-files=all", "--ignored"):
        raise ValueError(f"Expected a clean checkout at {path}.")


@dataclass(frozen=True)
class Source:
    task: Path
    helpers: Path
    plugin: Path
    instruction: str
    skill_command: str
    agent_seconds: int
    verifier_seconds: int
    cpus: int
    memory_mb: int
    allow_internet: bool

    @classmethod
    def load(cls, local: Path) -> "Source":
        aif = local / "skill-evals"
        plugin = local / "claude-temporal-plugin"
        _check_checkout(aif, AIF_SHA)
        _check_checkout(plugin, PLUGIN_SHA)
        task = aif / "datasets" / DATASET / TASK
        task_config = tomllib.loads((task / "task.toml").read_text())
        plugin_name = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text())["name"]
        target = task_config["metadata"]["efficacy"]["target_skill"]
        if not (plugin / "skills" / target / "SKILL.md").is_file():
            raise ValueError("The pinned Claude plugin is missing the target skill.")
        environment = task_config["environment"]
        return cls(
            task=task,
            helpers=aif / "temporal_evals" / "verifier",
            plugin=plugin,
            instruction=(task / "instruction.md").read_bytes().decode("utf-8"),
            skill_command=f"{plugin_name}:{target}",
            agent_seconds=math.ceil(task_config["agent"]["timeout_sec"]),
            verifier_seconds=math.ceil(task_config["verifier"]["timeout_sec"]),
            cpus=environment["cpus"],
            memory_mb=environment["memory_mb"],
            allow_internet=environment["allow_internet"],
        )

    def matrix(self, queue: str, repetitions: int, concurrency: int) -> AgentExperimentInput:
        return AgentExperimentInput(
            agent=ClaudeEfficacyAgent.__name__,
            agent_task_queue=queue,
            eval_suite=ClaudeEfficacyEvals.__name__,
            tasks=[
                ExperimentTask(
                    id=TASK,
                    handler="solve",
                    payload={"text": self.instruction},
                    expected_output=self.verifier_seconds,
                )
            ],
            variants=[
                AgentVariant(id="baseline", start_data=TrialSettings().model_dump()),
                AgentVariant(
                    id="plugin",
                    start_data=TrialSettings(skill_command=self.skill_command).model_dump(),
                ),
            ],
            repetitions=repetitions,
            max_concurrency=concurrency,
            trial_timeout_seconds=self.agent_seconds
            + self.verifier_seconds
            + SETUP_SECONDS
            + CLOSE_SECONDS
            + GRADING_OVERHEAD_SECONDS,
        )


async def _check_model() -> ModelEndpoint:
    endpoint = ModelEndpoint.load()
    await endpoint.probe()
    return endpoint


async def _build_image(source: Source) -> str:
    await docker("info")
    await docker("pull", BASE_IMAGE, timeout=600)
    image = (
        await docker("build", "--quiet", str(source.task / "environment"), timeout=600)
    ).strip()
    await docker(
        "run",
        "--rm",
        "--network",
        "none",
        "--entrypoint",
        "/bin/bash",
        image,
        "-ec",
        "command -v claude uv temporal python3 timeout && claude --version",
    )
    return image


async def run_matrix(
    client: Client,
    source: Source,
    image: str,
    artifacts: Path,
    repetitions: int,
    concurrency: int,
    endpoint: ModelEndpoint,
) -> bool:
    queue = f"aif-{EXPERIMENT}-{uuid4().hex}"
    artifacts.mkdir(mode=0o700)
    containers = TrialContainers(
        image=image,
        endpoint=endpoint,
        task=source.task,
        helpers=source.helpers,
        plugin=source.plugin,
        skill_command=source.skill_command,
        artifact_root=artifacts,
        agent_seconds=source.agent_seconds,
        verifier_seconds=source.verifier_seconds,
        cpus=source.cpus,
        memory_mb=source.memory_mb,
        allow_internet=source.allow_internet,
    )
    try:
        async with Worker(
            client,
            task_queue=queue,
            workflows=[
                AgentExperiment,
                ClaudeEfficacyAgent,
                ClaudeEfficacyEvals,
                GradeClosedTrial,
            ],
            activities=[containers.prepare_trial, containers.grade_trial],
            plugins=[
                ClaudeAgentSDKPlugin(
                    connector=containers,
                    connection_hooks=containers.connection_hooks(),
                )
            ],
        ):
            handle = await client.start_workflow(
                AgentExperiment.run,
                source.matrix(queue, repetitions, concurrency),
                id=queue,
                task_queue=queue,
            )
            print(
                f"Experiment {handle.id} run {handle.first_execution_run_id}",
                flush=True,
            )
            result = await handle.result()
            outcomes = {"baseline": Counter(), "plugin": Counter()}
            trial_summaries = []
            for trial in result.trials:
                execution = trial.agent_execution
                sandbox = containers.trials.get(execution.workflow_id) if execution else None
                grade_path = sandbox.artifacts / "grade-result.json" if sandbox else None
                evidence_execution = None
                if sandbox and sandbox.container_created and not grade_path.exists():
                    evidence_execution = await client.start_workflow(
                        GradeClosedTrial.run,
                        args=[
                            GradeRequest(
                                agent_id=execution.workflow_id,
                                agent_error=trial.agent_error,
                            ),
                            source.verifier_seconds,
                        ],
                        id=f"{execution.workflow_id}/evidence",
                        task_queue=queue,
                    )
                    await evidence_execution.result()
                grade = (
                    json.loads(grade_path.read_text()) if grade_path and grade_path.exists() else {}
                )
                details = grade.get("details") or {}
                outcome = details.get(
                    "outcome",
                    "agent_error" if trial.agent_error else "evaluation_error",
                )
                if sandbox and sandbox.setup_error:
                    outcome = "sandbox_error"
                trial_summaries.append(
                    {
                        "arm": trial.variant_id,
                        "repetition": trial.repetition,
                        "outcome": outcome,
                        "agent_execution": execution.model_dump() if execution else None,
                        "eval_execution": trial.eval_execution.model_dump()
                        if trial.eval_execution
                        else None,
                        "grade": str(grade_path) if grade else None,
                        "evidence_workflow_id": evidence_execution.id
                        if evidence_execution
                        else None,
                    }
                )
                outcomes[trial.variant_id][outcome] += 1
                print(
                    f"{trial.variant_id} #{trial.repetition} {outcome} {execution}",
                    flush=True,
                )
            (artifacts / "experiment.json").write_text(result.model_dump_json(indent=2))
            (artifacts / "summary.json").write_text(
                json.dumps(
                    {
                        "experiment": EXPERIMENT,
                        "model": MODEL,
                        "effort": EFFORT,
                        "dataset": DATASET,
                        "task": TASK,
                        "aif_sha": AIF_SHA,
                        "plugin_sha": PLUGIN_SHA,
                        "base_image": BASE_IMAGE,
                        "task_image_id": image,
                        "repetitions_per_arm": repetitions,
                        "experiment_workflow_id": result.experiment_id,
                        "experiment_run_id": result.experiment_run_id,
                        "outcomes": outcomes,
                        "trials": trial_summaries,
                    },
                    indent=2,
                )
            )
            return all(arm["pass"] + arm["fail"] == repetitions for arm in outcomes.values())
    finally:
        cleanup = await asyncio.gather(
            *(containers.remove(trial) for trial in containers.trials.values()),
            return_exceptions=True,
        )
        for error in cleanup:
            if isinstance(error, Exception):
                print(f"Trial cleanup failed: {error}", flush=True)


async def main_async(args: argparse.Namespace) -> int:
    source = Source.load(args.local_dir)
    print(f"{EXPERIMENT} {DATASET}/{TASK} {MODEL} effort={EFFORT}")
    print(f"AIF: {AIF_SHA}\nPlugin: {PLUGIN_SHA} /{source.skill_command}")
    print(
        f"Limits: agent {source.agent_seconds}s, verifier {source.verifier_seconds}s",
        flush=True,
    )
    if args.plan:
        print(f"Arms: baseline, plugin. Smoke: 1/arm. Full: {FULL_REPETITIONS}/arm.")
        return 0
    preflight = await asyncio.gather(
        _build_image(source),
        _check_model(),
        Client.connect(
            args.temporal_address,
            plugins=[AgentKitPlugin(evaluators=ClaudeEfficacyEvals.evaluators)],
        ),
        return_exceptions=True,
    )
    failed = False
    for check, response in zip(
        ("Docker/image", "Claude/model", "Temporal"), preflight, strict=True
    ):
        if isinstance(response, Exception):
            print(f"{check} preflight failed: {response}")
            failed = True
        else:
            print(f"{check} preflight passed")
    if failed:
        return 2
    image, endpoint, client = preflight
    if args.preflight:
        return 0
    root = args.local_dir / "runs" / uuid4().hex
    root.mkdir(parents=True, mode=0o700)
    print(f"Private evidence: {root}", flush=True)
    smoke_ok = await run_matrix(
        client, source, image, root / "smoke", 1, min(args.concurrency, 2), endpoint
    )
    if not smoke_ok:
        return 1
    if args.full:
        return (
            0
            if await run_matrix(
                client,
                source,
                image,
                root / "full",
                FULL_REPETITIONS,
                args.concurrency,
                endpoint,
            )
            else 1
        )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-dir", type=lambda path: Path(path).resolve(), required=True)
    parser.add_argument("--temporal-address", default="127.0.0.1:17233")
    parser.add_argument("--concurrency", type=int, choices=range(1, 5), default=2)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--plan",
        action="store_true",
        help="Validate the source pins and print the experiment plan.",
    )
    mode.add_argument(
        "--preflight",
        action="store_true",
        help="Check Docker, image, model and Temporal.",
    )
    mode.add_argument(
        "--full",
        action="store_true",
        help="Run 10 trials per arm after a successful smoke pair.",
    )
    args = parser.parse_args()
    # Artifacts can contain private prompts and generated code.
    os.umask(0o077)
    raise SystemExit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
