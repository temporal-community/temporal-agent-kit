import asyncio
import shutil
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import claude_agent_sdk
import pytest
from examples.terminal_bench import benchmark, connection, docker_tools, run
from temporal_agent_kit.ai_sdks.claude_agent_sdk import (
    ConnectActivityInput,
    SubprocessConnector,
)
from temporalio import activity
from temporalio.client import WorkflowExecutionStatus
from temporalio.exceptions import ApplicationError
from tests.ai_sdks.claude_agent_sdk._helpers import (
    MockAnthropic,
    call_tools_then_reply,
    tool_results,
    tool_use,
)


async def test_worker_redacts_auth_token_from_claude_diagnostics(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://anthropic.example")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "dummy-auth-token")
    monkeypatch.setattr(
        activity, "info", lambda: SimpleNamespace(workflow_run_id="test-run")
    )

    async def connect(self, request):
        assert request.env["ANTHROPIC_BASE_URL"] == "https://anthropic.example"
        diagnostic = f"Rejected bearer token {request.env['ANTHROPIC_AUTH_TOKEN']}"
        self._stderr(diagnostic)
        raise claude_agent_sdk.ClaudeSDKError(diagnostic)

    monkeypatch.setattr(SubprocessConnector, "connect", connect)
    request = ConnectActivityInput(args=[], env={}, cli_path=None)
    with pytest.raises(ApplicationError) as error:
        await connection.BenchmarkConnector(tmp_path).connect(request)

    assert error.value.message == "Rejected bearer token [REDACTED]"
    assert capsys.readouterr().err == "Rejected bearer token [REDACTED]\n"
    assert "ANTHROPIC_AUTH_TOKEN" not in request.env

    message = {"type": "result", "result": "Rejected bearer token dummy-auth-token"}
    await connection.BenchmarkConnectionHooks().on_message(message, None)
    assert message["result"] == "Rejected bearer token [REDACTED]"


async def test_experiment_runs_kit_shell_and_scores_after_agent_closes(
    tmp_path, monkeypatch
):
    task_id = "cargo-flight-dispatch"
    task = tmp_path / "tasks" / task_id
    task.mkdir(parents=True)
    (task / "task.toml").touch()
    (task / "instruction.md").write_text("Write the flight plan.")
    logs = tmp_path / "logs"
    logs.mkdir()
    workspace_id = "trial-container"
    submissions = {}
    executions = {}

    async def start_workspace(workspace):
        workspace.container = workspace_id
        submissions[workspace_id] = workspace.logs / "flight_plan.json"
        info = activity.info()
        executions[workspace_id] = (info.workflow_id, info.workflow_run_id)

    async def docker(*args, **_options):
        assert args[:2] == ("exec", workspace_id)
        assert args[-1] == "write flight plan"
        submissions[workspace_id].write_text('{"ready": true}')
        return 0, "Saved", ""

    async def verify(workspace):
        workflow_id, run_id = executions[workspace.container]
        handle = activity.client().get_workflow_handle(workflow_id, run_id=run_id)
        assert (await handle.describe()).status == WorkflowExecutionStatus.COMPLETED
        assert submissions[workspace.container].read_text() == '{"ready": true}'
        return 1.0

    monkeypatch.setattr(benchmark, "start_workspace", start_workspace)
    monkeypatch.setattr(benchmark, "verify_workspace", verify)
    monkeypatch.setattr(benchmark, "remove_workspace", AsyncMock())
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
        request = benchmark.build_experiment([task_id], ["claude-test-model"])
        result = await asyncio.wait_for(
            run.run_experiment(request, tmp_path, logs), timeout=60
        )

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


def test_experiment_reserves_time_for_verification():
    request = benchmark.build_experiment(["cargo-flight-dispatch"], ["test-model"])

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
    workspace = benchmark.Workspace(
        task=tmp_path,
        logs=logs,
        name="trial",
        config={
            "artifacts": ["/app/output/report.json", "/workspace/results"],
            "environment": {"cpus": 1, "memory_mb": 256, "build_timeout_sec": 60},
            "verifier": {"timeout_sec": 60},
        },
    )

    async def build_image(task, folder, timeout):
        return "test-image"

    async def docker(*args, **_options):
        name = "trial-verifier"
        match args:
            case ("run", *_):
                pass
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

    monkeypatch.setattr(benchmark, "build_image", build_image)
    monkeypatch.setattr(benchmark, "docker", docker)

    assert asyncio.run(benchmark.verify_artifacts(workspace, artifacts)) == 1
