"""Worker-side Claude Code environment and diagnostics for local trials."""

import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from claude_agent_sdk import ClaudeSDKError, Transport
from temporal_agent_kit.ai_sdks.claude_agent_sdk import (
    AgentKitConnectionHooks,
    ConnectActivityInput,
    Output,
    SubprocessConnector,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError


def redact_auth_token(message: str) -> str:
    token = os.getenv("ANTHROPIC_AUTH_TOKEN")
    return message.replace(token, "[REDACTED]") if token else message


def anthropic_env() -> dict[str, str]:
    url = os.getenv("ANTHROPIC_BASE_URL", "").strip()
    if not url:
        raise ValueError("Set ANTHROPIC_BASE_URL to run the benchmark.")
    token = os.getenv("ANTHROPIC_AUTH_TOKEN")
    if not token:
        raise ValueError("Set ANTHROPIC_AUTH_TOKEN to run the benchmark.")
    return {"ANTHROPIC_BASE_URL": url, "ANTHROPIC_AUTH_TOKEN": token}


class BenchmarkConnector(SubprocessConnector):
    """Start Claude Code with credentials supplied by the worker."""

    def __init__(self, session_root: Path) -> None:
        super().__init__(
            stderr=lambda line: print(redact_auth_token(line), file=sys.stderr)
        )
        self.session_root = session_root

    async def connect(self, request: ConnectActivityInput) -> Transport:
        run_id = activity.info().workflow_run_id
        assert run_id is not None
        session_dir = self.session_root / run_id
        session_dir.mkdir(exist_ok=True)
        env = {
            **request.env,
            **anthropic_env(),
            "ANTHROPIC_API_KEY": "",
            "CLAUDE_CODE_OAUTH_TOKEN": "",
            "CLAUDE_CONFIG_DIR": str(session_dir),
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        }
        try:
            return await super().connect(
                replace(request, cwd=str(session_dir), env=env)
            )
        except ClaudeSDKError as error:
            raise ApplicationError(
                redact_auth_token(str(error)),
                type=type(error).__name__,
                non_retryable=True,
            ) from None


class BenchmarkConnectionHooks(AgentKitConnectionHooks):
    """Redact worker credentials before the SDK publishes events or signals."""

    async def on_message(self, message: Output, query_context: object) -> None:
        token = os.getenv("ANTHROPIC_AUTH_TOKEN")
        if token:
            message.update(_redact_output(message, token))
        await super().on_message(message, query_context)


def _redact_output(value: Any, token: str) -> Any:
    if isinstance(value, str):
        return value.replace(token, "[REDACTED]")
    if isinstance(value, dict):
        return {key: _redact_output(item, token) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_output(item, token) for item in value]
    return value
