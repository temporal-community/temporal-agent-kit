from __future__ import annotations

import uuid
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest

from temporal_agent_kit.ai_sdks.claude_agent_sdk import AgentKitConnectionHooks, ClaudeAgentSDKPlugin
from tests.ai_sdks.claude_agent_sdk.lineage_workflow import DiceGame1, DiceGame2
from tests.ai_sdks.claude_agent_sdk._helpers import MockAnthropic, model_reply, text, tool_results, tool_use
from tests.dice.harness import dice_scenarios, run_match


def _respond(body: dict[str, Any]) -> bytes:
    results = tool_results(body)
    if not results:
        names = [tool["name"] for tool in body["tools"] if tool["name"].startswith("mcp__agent_kit__roll_")]
        return model_reply(*(tool_use(f"toolu_{uuid.uuid4().hex}", name) for name in names))

    rolls = [result.content.strip() for result in results.values()]
    return model_reply(text(rolls[0] if len(rolls) == 1 else f"Rolls: {', '.join(rolls)}"))


@dice_scenarios(DiceGame1, DiceGame2)
async def test_lineage_workflow(live: bool, game: type, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")
    monkeypatch.setenv("CLAUDE_CODE_DISABLE_AUTO_MODE", "1")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.chdir(tmp_path)

    async with nullcontext() if live else MockAnthropic(_respond) as api:
        if api is not None:
            monkeypatch.setenv("ANTHROPIC_BASE_URL", api.url)
            monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")

        await run_match(
            game,
            plugins=[ClaudeAgentSDKPlugin(connection_hooks=AgentKitConnectionHooks)],
            live=live,
        )
