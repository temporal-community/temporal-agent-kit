"""Manage Terminal-Bench Docker workspaces and connect Claude Code to them."""

from __future__ import annotations

import asyncio
import re
import tarfile
import tomllib
from base64 import b64encode
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import timedelta
from hashlib import file_digest
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryFile
from urllib.request import urlopen

from claude_agent_sdk import Transport
from examples.terminal_bench.workflow import PREPARE_CODING_WORKSPACE, CodingWorkspace
from temporalio import activity
from temporalio.claude_agent_sdk import ConnectActivityInput, SubprocessConnector
from temporalio.exceptions import ApplicationError

# Starting a container on a cold host can include pulling a benchmark image.
CONTAINER_START_TIMEOUT_SECONDS = 900
VERIFIER_ACTIVITY_TIMEOUT = timedelta(minutes=100)

_CLAUDE_PACKAGE = (
    "https://registry.npmjs.org/@anthropic-ai/claude-code-linux-x64/"
    "-/claude-code-linux-x64-2.1.301.tgz"
)
_CLAUDE_PACKAGE_SHA512 = "JNe0VzIuXdaBrtlh+fY2SX5AQLDf8BDfIKrylOWK528AZ/aAq2bJt4SBkPikZ0CvecUbL0YN22Xe7eltAWCJGg=="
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


def download_claude_code(destination: Path) -> None:
    with TemporaryFile() as archive:
        with urlopen(_CLAUDE_PACKAGE, timeout=60) as response:
            copyfileobj(response, archive)
        archive.seek(0)
        digest = b64encode(file_digest(archive, "sha512").digest()).decode("ascii")
        if digest != _CLAUDE_PACKAGE_SHA512:
            raise ValueError("Claude Code package checksum did not match.")
        archive.seek(0)
        with tarfile.open(fileobj=archive, mode="r:gz") as package:
            executable = package.extractfile("package/claude")
            if executable is None:
                raise ValueError("Claude Code package did not contain the executable.")
            with executable, destination.open("wb") as output:
                copyfileobj(executable, output)
    destination.chmod(0o755)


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


async def start_workspace(workspace: Workspace, claude_binary: Path) -> None:
    config = workspace.config["environment"]
    cpus, memory = str(config["cpus"]), f"{config['memory_mb']}m"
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
        "--mount",
        f"type=bind,source={claude_binary.resolve()},target={_CLAUDE},readonly",
        "--entrypoint",
        "/bin/sleep",
        workspace.images.environment,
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
        claude_binary: Path,
    ) -> None:
        self.dataset = dataset
        self.logs = logs
        self.images = images
        self.claude_binary = claude_binary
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
        await start_workspace(workspace, self.claude_binary)
        return CodingWorkspace(container=workspace.name)


current_benchmark = ContextVar[LocalBenchmark]("current_benchmark")
