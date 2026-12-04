"""Check Docker transport and the CSV conversion's workspace output."""

import json
from unittest.mock import AsyncMock

import pytest
from examples.claude_csv_eval import container, verify
from temporal_agent_kit.ai_sdks.claude_agent_sdk import ConnectActivityInput


async def test_connector_starts_claude_with_container_cwd_and_stdio(monkeypatch):
    connect = AsyncMock()
    monkeypatch.setattr(container.SubprocessConnector, "connect", connect)
    monkeypatch.setattr(container.shutil, "which", lambda _: "/bin/docker")

    connector = container.DockerClaudeConnector("trial")
    await connector.connect(
        ConnectActivityInput(
            ["--print"],
            {"CLAUDE_CODE_ENTRYPOINT": "sdk-py"},
            cli_path=None,
            cwd="/workspace",
        )
    )

    (request,) = connect.call_args.args
    assert request.cli_path == "/bin/docker"
    assert request.cwd is None
    assert request.args[:5] == ["exec", "-i", "--workdir", "/workspace", "--env"]
    assert request.args[-3:] == ["trial", "claude", "--print"]
    assert "--env" in request.args and "ANTHROPIC_API_KEY" in request.args
    assert "ANTHROPIC_API_KEY" not in request.env


@pytest.mark.parametrize(
    ("output", "matches"),
    [
        (
            '[{"item":"notebook","amount":12},{"item":"pen","amount":5},{"item":"folder","amount":25}]',
            True,
        ),
        (
            '[{"item":"notebook","amount":"12"},{"item":"pen","amount":"5"},{"item":"folder","amount":"25"}]',
            False,
        ),
        (
            '[{"item":"pen","amount":5},{"item":"notebook","amount":12},{"item":"folder","amount":25}]',
            False,
        ),
        ("{", False),
    ],
)
def test_verifier_grades_the_saved_json(tmp_path, output, matches):
    path = tmp_path / "sales.json"
    path.write_text(output)

    assert verify.grade(path, verify.EXPECTED_ROWS)["matches"] is matches


async def test_missing_output_fails_the_evaluation(monkeypatch, tmp_path):
    details = verify.grade(tmp_path / "sales.json", verify.EXPECTED_ROWS)
    docker = AsyncMock(return_value=json.dumps(details))
    monkeypatch.setattr(container, "docker", docker)

    result = await container.WorkspaceVerifier("trial").verify_workspace(
        verify.EXPECTED_ROWS
    )

    assert json.loads(docker.call_args.args[-1]) == verify.EXPECTED_ROWS
    assert result.verdict == "fail"
    assert result.reasoning == "The workspace did not contain sales.json."
