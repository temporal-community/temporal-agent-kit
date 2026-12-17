"""Launch Claude Code inside a task container via the SDK connector."""

import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from claude_agent_sdk import Transport
from examples.terminal_bench.docker_tools import CONTAINER_START_TIMEOUT_SECONDS, docker
from temporalio.claude_agent_sdk import ConnectActivityInput, SubprocessConnector

_SANDBOX = Path(__file__).with_name("sandbox")
_CLAUDE = "/usr/local/bin/agent-kit-claude"
_CONTAINER_ENV = (
    "ANTHROPIC_BASE_URL=http://model-proxy:8080",
    "ANTHROPIC_AUTH_TOKEN=sandbox-proxy",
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


@asynccontextmanager
async def model_proxy() -> AsyncIterator[str]:
    endpoint = urlsplit(os.environ["ANTHROPIC_BASE_URL"])
    if (
        endpoint.scheme not in {"http", "https"}
        or not endpoint.hostname
        or endpoint.username is not None
        or endpoint.query
        or endpoint.fragment
    ):
        raise ValueError("ANTHROPIC_BASE_URL must be an HTTP(S) base URL.")
    name = f"tak-bench-{uuid4().hex}"
    private_network = f"{name}-private"
    egress_network = f"{name}-egress"
    try:
        await docker(
            "network",
            "create",
            "--internal",
            "--opt=com.docker.network.bridge.gateway_mode_ipv4=isolated",
            private_network,
        )
        await docker("network", "create", egress_network)
        await docker(
            "run",
            "--detach",
            "--name",
            name,
            "--network",
            egress_network,
            "--env",
            "ANTHROPIC_AUTH_TOKEN",
            "--env",
            f"TAK_ANTHROPIC_ORIGIN={endpoint.scheme}://{endpoint.netloc}",
            "--env",
            f"TAK_ANTHROPIC_PATH={endpoint.path.rstrip('/')}",
            "--mount",
            f"type=bind,source={(_SANDBOX / 'Caddyfile').resolve()},target=/etc/caddy/Caddyfile,readonly",
            "caddy:2.10.2-alpine",
            timeout=CONTAINER_START_TIMEOUT_SECONDS,
        )
        await docker(
            "network", "connect", "--alias", "model-proxy", private_network, name
        )
        yield private_network
    finally:
        await docker("rm", "--force", name, check=False)
        await docker("network", "rm", private_network, egress_network, check=False)
