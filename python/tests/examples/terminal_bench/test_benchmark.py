import asyncio
import shutil
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from examples.terminal_bench import docker_tools, evaluators, run, workspaces
from temporalio import activity
from temporalio.client import WorkflowExecutionStatus
from tests.ai_sdks.claude_agent_sdk._helpers import (
    MockAnthropic,
    call_tools_then_reply,
    tool_results,
    tool_use,
)

TASK_IMAGES = workspaces.TaskImages(
    environment="benchmark:workspace", verifier="benchmark:verifier"
)


async def test_experiment_runs_kit_shell_and_scores_after_agent_closes(
    tmp_path, monkeypatch
):
    task_id = "cargo-flight-dispatch"
    task = tmp_path / "tasks" / task_id
    task.mkdir(parents=True)
    (task / "task.toml").write_text("[environment]\ncpus = 1\nmemory_mb = 256\n")
    (task / "instruction.md").write_text("Write the flight plan.")
    logs = tmp_path / "logs"
    logs.mkdir()
    submissions = {}
    executions = {}
    start_workspace = workspaces.start_workspace

    async def record_workspace(workspace):
        await start_workspace(workspace)
        submissions[workspace.name] = workspace.logs / "flight_plan.json"
        info = activity.info()
        executions[workspace.name] = (info.workflow_id, info.workflow_run_id)

    async def docker(*args, **_options):
        assert args[0] == "exec"
        assert args[-1] == "write flight plan"
        submissions[args[1]].write_text('{"ready": true}')
        return 0, "Saved", ""

    async def verify(workspace):
        workflow_id, run_id = executions[workspace.name]
        handle = activity.client().get_workflow_handle(workflow_id, run_id=run_id)
        assert (await handle.describe()).status == WorkflowExecutionStatus.COMPLETED
        assert submissions[workspace.name].read_text() == '{"ready": true}'
        return 1.0

    start_container = AsyncMock(return_value=(0, "", ""))
    monkeypatch.setattr(workspaces, "docker", start_container)
    monkeypatch.setattr(workspaces, "start_workspace", record_workspace)
    monkeypatch.setattr(evaluators, "_verify_workspace", verify)
    monkeypatch.setattr(workspaces, "remove_workspace", AsyncMock())
    monkeypatch.setattr(run, "remove_workspace", AsyncMock())
    monkeypatch.setattr(docker_tools, "docker", docker)
    respond = call_tools_then_reply(
        tool_use(
            "toolu_benchmark_shell",
            "mcp__agent_kit__docker_exec",
            {"command": "write flight plan"},
        )
    )
    async with MockAnthropic(respond) as api:
        monkeypatch.setenv("ANTHROPIC_BASE_URL", api.url)
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "dummy-auth-token")
        request = workspaces.build_experiment([task_id], ["claude-test-model"])
        result = await asyncio.wait_for(
            run.run_experiment(request, tmp_path, logs, {task_id: TASK_IMAGES}),
            timeout=60,
        )

    start_container.assert_awaited_once()
    start_args = start_container.await_args.args
    assert start_args[0] == "run"
    assert start_args[-2] == TASK_IMAGES.environment
    [trial] = result.trials
    assert trial.eval_result is not None, trial.model_dump()
    assert trial.eval_result.verdict == "pass"
    shell = next(
        tool
        for tool in api.requests[0]["tools"]
        if tool["name"] == "mcp__agent_kit__docker_exec"
    )
    assert set(shell["input_schema"]["properties"]) == {"command"}
    [tool_result] = tool_results(api.requests[-1]).values()
    assert not tool_result.is_error
    assert "Saved" in tool_result.content


async def test_docker_timeout_names_operation_and_deadline(monkeypatch):
    process = Mock(
        returncode=None,
        communicate=AsyncMock(side_effect=TimeoutError),
        wait=AsyncMock(),
    )
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )

    with pytest.raises(TimeoutError, match=r"Docker cp timed out after 12s"):
        await docker_tools.docker(
            "cp", "trial:/app/output.json", "output.json", timeout=12
        )

    process.kill.assert_called_once()
    process.wait.assert_awaited_once()


def test_experiment_reserves_time_for_verification():
    request = workspaces.build_experiment(["cargo-flight-dispatch"], ["test-model"])

    assert timedelta(seconds=request.trial_timeout_seconds) > timedelta(
        hours=3, minutes=40
    )


def test_verifier_reads_saved_artifacts_at_their_original_paths(tmp_path, monkeypatch):
    logs = tmp_path / "trial"
    artifacts = logs / "artifacts"
    report = artifacts / "app/output/report.json"
    report.parent.mkdir(parents=True)
    report.write_text('{"total": 42}')
    results = artifacts / "workspace/results"
    results.mkdir(parents=True)
    (results / "summary.txt").write_text("completed\n")

    container = tmp_path / "container"
    stale_results = container / "workspace/results"
    stale_results.mkdir(parents=True)
    (stale_results / "stale.txt").touch()
    workspace = workspaces.Workspace(
        logs=logs,
        name="trial",
        config={
            "artifacts": ["/app/output/report.json", "/workspace/results"],
            "environment": {"cpus": 1, "memory_mb": 256},
            "verifier": {"timeout_sec": 60},
        },
        images=TASK_IMAGES,
    )

    async def docker(*args, **_options):
        name = "trial-verifier"
        match args:
            case ("run", *options, image, "infinity"):
                assert image == TASK_IMAGES.verifier
                assert options[options.index("--network") + 1] == "none"
            case ("exec", _, "mkdir", "-p", *paths) | (
                "exec",
                "-w",
                "/",
                _,
                "mkdir",
                "-p",
                *paths,
            ):
                for path in paths:
                    (container / path.lstrip("/")).mkdir(parents=True, exist_ok=True)
            case ("exec", "-w", "/", _, "rm", "-rf", path):
                shutil.rmtree(container / path.lstrip("/"))
            case ("cp", source, destination) if destination.startswith(f"{name}:/"):
                target = container / destination.removeprefix(f"{name}:/")
                if target.is_dir() and not source.endswith("/."):
                    target /= Path(source).name
                if Path(source).is_dir():
                    shutil.copytree(source, target, dirs_exist_ok=True)
                else:
                    shutil.copyfile(source, target)
            case ("exec", _, "bash", "/tests/test.sh"):
                assert (
                    container / "app/output/report.json"
                ).read_text() == '{"total": 42}'
                assert sorted(path.name for path in stale_results.iterdir()) == [
                    "summary.txt"
                ]
                assert (stale_results / "summary.txt").read_text() == "completed\n"
                (container / "logs/verifier/reward.txt").write_text("1\n")
            case ("cp", "trial-verifier:/logs/verifier", destination):
                shutil.copytree(
                    container / "logs/verifier", Path(destination) / "verifier"
                )
            case ("rm", "--force", "trial-verifier"):
                shutil.rmtree(container)
            case _:
                raise AssertionError(f"Unexpected Docker command: {args!r}")
        return 0, "", ""

    monkeypatch.setattr(evaluators, "docker", docker)

    assert asyncio.run(evaluators._verify_artifacts(workspace, artifacts)) == 1
