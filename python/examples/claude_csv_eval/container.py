"""Connect the Kit to Claude Code and run the verifier inside Docker."""

import asyncio
import json
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

from claude_agent_sdk import Transport
from pydantic import JsonValue
from temporal_agent_kit.ai_sdks.claude_agent_sdk import (
    ConnectActivityInput,
    SubprocessConnector,
)
from temporal_agent_kit.evals import EvaluatorResult, PassFail
from temporalio import activity
from temporalio.exceptions import ApplicationError

_CLAUDE_ENV = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "CLAUDE_CODE_OAUTH_TOKEN",
)


async def docker(*args: str, timeout: int = 30) -> str:
    result = await asyncio.to_thread(
        subprocess.run,
        ["docker", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Docker {args[0]} failed: {(result.stderr or result.stdout).strip()[-2000:]}"
        )
    return result.stdout


class DockerClaudeConnector:
    """Stream Claude Code's stdio through Docker while the Worker stays on the host."""

    def __init__(self, container: str) -> None:
        self._container = container
        self._subprocess = SubprocessConnector()

    async def connect(self, request: ConnectActivityInput) -> Transport:
        docker_cli = shutil.which("docker")
        if docker_cli is None:
            raise ApplicationError("Docker is required.", non_retryable=True)

        env_args = [
            arg for key in (*request.env, *_CLAUDE_ENV) for arg in ("--env", key)
        ]
        return await self._subprocess.connect(
            replace(
                request,
                cli_path=docker_cli,
                cwd=None,
                user=None,
                args=[
                    "exec",
                    "-i",
                    "--workdir",
                    request.cwd or "/workspace",
                    *env_args,
                    self._container,
                    "claude",
                    *request.args,
                ],
            )
        )


class WorkspaceVerifier:
    def __init__(self, container: str) -> None:
        self._container = container

    @activity.defn
    async def verify_workspace(self, expected_rows: list[JsonValue]) -> EvaluatorResult:
        verifier = Path(__file__).with_name("verify.py").read_text()
        output = await docker(
            "exec", self._container, "python", "-c", verifier, json.dumps(expected_rows)
        )
        details = json.loads(output)
        return EvaluatorResult(
            status="completed",
            verdict=PassFail.PASS if details["matches"] else PassFail.FAIL,
            reasoning=details["reason"],
            details=details,
        )
