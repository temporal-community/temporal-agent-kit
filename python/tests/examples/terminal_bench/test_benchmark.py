import asyncio
import json
import os
import shutil
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from examples.terminal_bench import docker, evaluators, run
from temporal_agent_kit.evals import ExperimentTask, TrialScored
from temporalio import activity
from temporalio.claude_agent_sdk import ConnectActivityInput
from temporalio.client import WorkflowExecutionStatus
from tests.ai_sdks.claude_agent_sdk._helpers import (
    MockAnthropic,
    call_tools_then_reply,
    tool_results,
    tool_use,
)

TASK_IMAGES = docker.TaskImages(
    environment="benchmark:workspace", verifier="benchmark:verifier"
)


async def test_claude_connector_routes_stdio_to_task_container(monkeypatch):
    connect = AsyncMock()
    monkeypatch.setattr(docker.SubprocessConnector, "connect", connect)
    container = "tbench-00000000-0000-0000-0000-000000000000"
    request = ConnectActivityInput(
        args=["--output-format", "stream-json"],
        env={
            "TAK_CLAUDE_CONTAINER": container,
            "ANTHROPIC_API_KEY": "workflow-api-key",
        },
        cli_path=None,
        cwd="/worker",
        user="worker",
        max_buffer_size=100_000,
    )

    assert await docker.DockerClaudeConnector().connect(request) is connect.return_value

    [routed] = connect.await_args.args
    assert routed.cli_path == "docker"
    assert routed.cwd is None
    assert routed.user is None
    assert routed.env == {}
    assert routed.max_buffer_size == request.max_buffer_size
    assert routed.args[:2] == ["exec", "--interactive"]
    env_flags = [
        value
        for option, value in zip(routed.args, routed.args[1:])
        if option == "--env"
    ]
    assert "ANTHROPIC_API_KEY" in env_flags
    assert routed.args[-4:] == [
        container,
        "/usr/local/bin/agent-kit-claude",
        *request.args,
    ]
    assert all("workflow-api-key" not in arg for arg in routed.args)


@pytest.mark.skipif(
    os.getenv("TAK_TEST_DOCKER") != "1", reason="requires Docker and published images"
)
async def test_experiment_runs_claude_in_task_image_and_scores_after_close(
    tmp_path, monkeypatch
):
    task_id = "cargo-flight-dispatch"
    task = tmp_path / "tasks" / task_id
    task.mkdir(parents=True)
    (task / "task.toml").write_text("[environment]\ncpus = 1\nmemory_mb = 512\n")
    logs = tmp_path / "logs"
    logs.mkdir()
    executions = {}
    start_workspace = docker.start_workspace

    async def record_workspace(workspace, claude_binary):
        await start_workspace(workspace, claude_binary)
        _, output, _ = await docker.docker("inspect", workspace.name)
        [container] = json.loads(output)
        assert container["Config"]["Image"] == workspace.images.environment
        [mount] = container["Mounts"]
        assert mount["Destination"] == "/usr/local/bin/agent-kit-claude"
        assert mount["RW"] is False
        info = activity.info()
        executions[workspace.name] = (info.workflow_id, info.workflow_run_id)

    async def verify(workspace):
        workflow_id, run_id = executions[workspace.name]
        handle = activity.client().get_workflow_handle(workflow_id, run_id=run_id)
        assert (await handle.describe()).status == WorkflowExecutionStatus.COMPLETED
        _, output, _ = await docker.docker(
            "exec", workspace.name, "cat", "/app/flight_plan.json"
        )
        assert output == '{"ready": true}'
        return 1.0

    monkeypatch.setattr(docker, "start_workspace", record_workspace)
    monkeypatch.setattr(evaluators, "_verify_workspace", verify)
    respond = call_tools_then_reply(
        tool_use(
            "toolu_benchmark_shell",
            "Bash",
            {
                "command": """test "$PWD" = /app && printf '{"ready": true}' > flight_plan.json"""
            },
        )
    )
    async with MockAnthropic(respond) as api:
        monkeypatch.setenv(
            "ANTHROPIC_BASE_URL", api.url.replace("127.0.0.1", "host.docker.internal")
        )
        monkeypatch.setenv("ANTHROPIC_API_KEY", "dummy-api-key")
        experiment_task = ExperimentTask(
            id=task_id,
            input={
                "environment": {"id": task_id, "revision": run.REVISION},
                "instructions": "Write the flight plan.",
            },
        )
        request = run.build_experiment([experiment_task], ["claude-test-model"])
        images = docker.TaskImages(
            environment=(
                "harborframework/terminal-bench:"
                "cargo-flight-dispatch-environment-d56b93286a34dcf7"
                "@sha256:1f78d169d5540528f327d437df1c595e478ad658760f9540d0aad3e83a136532"
            ),
            verifier=TASK_IMAGES.verifier,
        )
        result = await asyncio.wait_for(
            run.run_experiment(request, tmp_path, logs, {task_id: images}),
            timeout=180,
        )

    [trial] = result.trials
    assert result.dataset_id == request.dataset.id
    assert trial.trial.task_id == task_id
    assert isinstance(trial.outcome, TrialScored), trial.model_dump()
    assert trial.outcome.result.verdict == "pass"
    assert "Write the flight plan." in str(api.requests[0]["messages"])
    [tool_result] = tool_results(api.requests[-1]).values()
    assert not tool_result.is_error, tool_result.content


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
        await docker.docker("cp", "trial:/app/output.json", "output.json", timeout=12)

    process.kill.assert_called_once()
    process.wait.assert_awaited_once()


def test_bundled_task_can_be_loaded_into_an_experiment():
    task_ids = ["cargo-flight-dispatch"]
    tasks = run.load_tasks(run.DATASET_DIR, task_ids)
    images = run.load_task_images(run.DATASET_DIR / "prebuilt-images.json", task_ids)
    request = run.build_experiment(tasks, list(run.MODELS))

    assert [task.id for task in request.dataset.tasks] == task_ids
    assert list(images) == task_ids
    assert all(
        "@sha256:" in image.environment and "@sha256:" in image.verifier
        for image in images.values()
    )


def test_experiment_reserves_time_for_verification():
    task = ExperimentTask(
        id="cargo-flight-dispatch",
        input={
            "environment": {
                "id": "cargo-flight-dispatch",
                "revision": run.REVISION,
            },
            "instructions": "Write the flight plan.",
        },
    )
    request = run.build_experiment([task], ["test-model"])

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
    workspace = docker.Workspace(
        logs=logs,
        name="trial",
        config={
            "artifacts": ["/app/output/report.json", "/workspace/results"],
            "environment": {"cpus": 1, "memory_mb": 256},
            "verifier": {"timeout_sec": 60},
        },
        images=TASK_IMAGES,
    )

    async def fake_docker(*args, **_options):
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

    monkeypatch.setattr(evaluators, "docker", fake_docker)

    assert asyncio.run(evaluators._verify_artifacts(workspace, artifacts)) == 1
