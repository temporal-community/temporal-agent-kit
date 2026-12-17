"""Manage Terminal-Bench Docker workspaces and connect Claude Code to them."""

from __future__ import annotations

import asyncio
import re
import tomllib
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

from claude_agent_sdk import Transport
from examples.terminal_bench.workflow import PREPARE_CODING_WORKSPACE, CodingWorkspace
from temporalio import activity
from temporalio.claude_agent_sdk import ConnectActivityInput, SubprocessConnector
from temporalio.exceptions import ApplicationError

# Starting a container on a cold host can include pulling a benchmark image.
CONTAINER_START_TIMEOUT_SECONDS = 900
VERIFIER_ACTIVITY_TIMEOUT = timedelta(minutes=100)

_SANDBOX = Path(__file__).with_name("sandbox")
_CLAUDE = "/usr/local/bin/agent-kit-claude"
_CONTAINER_ENV = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1",
    "CLAUDE_CODE_ENTRYPOINT=sdk-py",
    "CLAUDE_CODE_SDK_READS_SESSION_STATE=1",
    "CLAUDE_CONFIG_DIR=/tmp/tak-claude",
)


async def docker(
    *args: str, timeout: float = 60, check: bool = True
) -> tuple[int, str, str]:
    process = await asyncio.create_subprocess_exec(
        "docker",
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError) as error:
        if process.returncode is None:
            process.kill()
        await process.wait()
        if isinstance(error, TimeoutError):
            raise TimeoutError(
                f"Docker {args[0]} timed out after {timeout:g}s."
            ) from None
        raise
    out, err = stdout.decode(errors="replace"), stderr.decode(errors="replace")
    status = process.returncode
    assert status is not None
    if check and status:
        raise RuntimeError(
            f"Docker {args[0]} failed ({status}): {(err or out)[-3000:]}"
        )
    return status, out, err


class DockerClaudeConnector:
    async def connect(self, request: ConnectActivityInput) -> Transport:
        container = request.env.get("TAK_CLAUDE_CONTAINER", "")
        if not re.fullmatch(r"tbench-[0-9a-f-]{36}", container):
            raise ValueError("Claude Code requires a Terminal-Bench task container.")

        args = ["exec", "--interactive"]
        for entry in _CONTAINER_ENV:
            args.extend(("--env", entry))
        args.extend((container, _CLAUDE, *request.args))
        return await SubprocessConnector().connect(
            replace(request, cli_path="docker", args=args, cwd=None, env={}, user=None)
        )


async def build_task_image(task_image: str) -> str:
    dockerfile = _SANDBOX / "Dockerfile"
    digest = sha256(task_image.encode() + dockerfile.read_bytes()).hexdigest()[:24]
    image = f"tak-terminal-bench-claude:{digest}"
    await docker(
        "build",
        "--platform=linux/amd64",
        "--build-arg",
        f"TASK_IMAGE={task_image}",
        "--tag",
        image,
        "--file",
        str(dockerfile),
        str(_SANDBOX),
        timeout=CONTAINER_START_TIMEOUT_SECONDS,
    )
    return image


@dataclass
class TaskImages:
    environment: str
    verifier: str


@dataclass
class Workspace:
    logs: Path
    name: str
    config: dict
    images: TaskImages


async def start_workspace(workspace: Workspace) -> None:
    config = workspace.config["environment"]
    cpus, memory = str(config["cpus"]), f"{config['memory_mb']}m"
    image = await build_task_image(workspace.images.environment)
    await docker(
        "run",
        "--detach",
        "--platform=linux/amd64",
        "--name",
        workspace.name,
        "--cpus",
        cpus,
        "--memory",
        memory,
        "--security-opt",
        "no-new-privileges:true",
        "--entrypoint",
        "/bin/sleep",
        image,
        "infinity",
        timeout=CONTAINER_START_TIMEOUT_SECONDS,
    )


async def remove_workspace(workspace: Workspace) -> None:
    await docker("rm", "--force", workspace.name, check=False)


class LocalBenchmark:
    def __init__(
        self,
        dataset: Path,
        logs: Path,
        images: dict[str, TaskImages],
    ) -> None:
        self.dataset = dataset
        self.logs = logs
        self.images = images
        self.workspaces: dict[str, Workspace] = {}

    @activity.defn(name=PREPARE_CODING_WORKSPACE)
    async def prepare_coding_workspace(
        self, turn_id: str, workspace_id: str
    ) -> CodingWorkspace:
        if workspace_id not in self.images:
            raise ApplicationError(f"Unknown benchmark workspace: {workspace_id}")
        task = self.dataset / "tasks" / workspace_id
        logs = self.logs / f"{workspace_id}-{turn_id}"
        logs.mkdir()
        workspace = Workspace(
            logs=logs,
            name=f"tbench-{turn_id}",
            config=tomllib.loads((task / "task.toml").read_text()),
            images=self.images[workspace_id],
        )
        self.workspaces[turn_id] = workspace
        await start_workspace(workspace)
        return CodingWorkspace(container=workspace.name)


current_benchmark = ContextVar[LocalBenchmark]("current_benchmark")
