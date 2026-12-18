"""Score the files produced by a completed Terminal-Bench agent turn."""

import json
import math
import stat
from itertools import chain
from pathlib import Path, PurePosixPath

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from examples.terminal_bench.docker import (
        CONTAINER_START_TIMEOUT_SECONDS,
        VERIFIER_ACTIVITY_TIMEOUT,
        Workspace,
        current_benchmark,
        docker,
        remove_workspace,
    )
    from temporal_agent_kit import agent
    from temporal_agent_kit.agent_protocol import MessageHandlerError
    from temporal_agent_kit.evals import Check, Equals, EvalSuite, EvaluatorInput, EvaluatorResult


@agent.activity_evaluator_defn(
    activity_config=workflow.ActivityConfig(
        start_to_close_timeout=VERIFIER_ACTIVITY_TIMEOUT,
        retry_policy=RetryPolicy(maximum_attempts=1),
    ),
)
async def terminal_bench_reward(evaluation: EvaluatorInput) -> EvaluatorResult[float]:
    errors = evaluation.turn_events.source_events.of_type(MessageHandlerError).errors
    local = current_benchmark.get()
    workspace = local.workspaces.get(evaluation.turn_id)
    try:
        if errors:
            return EvaluatorResult(status="error", reasoning=errors[0])
        if workspace is None:
            return EvaluatorResult(
                status="error", reasoning="No local trial for this turn."
            )
        reward = await _verify_workspace(workspace)
        return EvaluatorResult(status="completed", value=reward)
    finally:
        if workspace is not None:
            await remove_workspace(workspace)
            del local.workspaces[evaluation.turn_id]


@agent.eval_suite_defn
class TerminalBenchEvals(EvalSuite):
    checks = (Check(terminal_bench_reward, criterion=Equals(1)),)


async def _verify_workspace(workspace: Workspace) -> float:
    artifacts = workspace.logs / "artifacts"
    artifacts.mkdir()
    for source in workspace.config["artifacts"]:
        target = artifacts / source.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        status, _, error = await docker(
            "cp",
            f"{workspace.name}:{source.rstrip('/')}",
            str(target),
            timeout=300,
            check=False,
        )
        if status and "Could not find the file" not in error:
            raise RuntimeError(f"Could not collect {source}: {error.strip()}")

    return await _verify_artifacts(workspace, artifacts)


async def _verify_artifacts(workspace: Workspace, artifacts: Path) -> float:
    verifier = workspace.config["verifier"]
    resources = workspace.config["environment"] | verifier.get("environment", {})
    name = f"{workspace.name}-verifier"
    try:
        await docker(
            "run",
            "--detach",
            "--platform=linux/amd64",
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
            workspace.images.verifier,
            "infinity",
            timeout=CONTAINER_START_TIMEOUT_SECONDS,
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
