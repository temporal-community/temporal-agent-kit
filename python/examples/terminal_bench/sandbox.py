"""Launch Claude Code inside a task container via the SDK connector."""

import re
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from claude_agent_sdk import Transport
from examples.terminal_bench.docker_tools import CONTAINER_START_TIMEOUT_SECONDS, docker
from temporalio.claude_agent_sdk import ConnectActivityInput, SubprocessConnector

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
