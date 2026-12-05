"""Hermetic checks for the efficacy experiment's arm, evidence and reward contracts."""

import json
import tarfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from examples.claude_aif_eval import container
from examples.claude_aif_eval.model import ModelEndpoint
from examples.claude_aif_eval.run import FULL_REPETITIONS, Source
from examples.claude_aif_eval.workflow import CLAUDE_MODEL, GradeRequest
from temporalio.client import WorkflowExecutionStatus


def test_pair_changes_only_skill_and_repetition_count(tmp_path):
    instruction = "Exact instruction.\n\n"
    source = Source(
        tmp_path,
        tmp_path,
        tmp_path,
        instruction,
        "temporal:temporal-developer",
        3600,
        600,
        2,
        8192,
        True,
    )
    smoke = source.matrix("queue", 1, 2)
    assert smoke.tasks[0].payload == {"text": instruction}
    assert smoke.tasks[0].expected_output == 600
    assert smoke.variants[0].start_data == {"skill_command": None}
    assert smoke.variants[1].start_data == {"skill_command": "temporal:temporal-developer"}
    assert smoke.trial_timeout_seconds > 4200
    full = source.matrix("queue", FULL_REPETITIONS, 2)
    assert full == smoke.model_copy(update={"repetitions": 10})


def test_explicit_invocation_is_observed_in_claude_transcript(tmp_path):
    target = "temporal-developer"
    user_prompt = {
        "type": "user",
        "message": {"content": f"/temporal:{target}\n\nPlease implement."},
    }
    expanded_prompt = {
        "type": "user",
        "message": {
            "content": [
                {
                    "type": "text",
                    "text": f"Base directory for this skill: /harbor/plugins/temporal/skills/{target}\n\nBody",
                }
            ]
        },
    }
    assert not container._recorded_skills(user_prompt)
    assert not container._recorded_skills({**expanded_prompt, "type": "assistant"})
    transcript = tmp_path / "session.jsonl"
    transcript.write_text("\n".join(map(json.dumps, (user_prompt, expanded_prompt))))
    with tarfile.open(tmp_path / "projects.tar", "w") as archive:
        archive.add(transcript, arcname="projects/workspace/session.jsonl")
    assert container._transcript_skills(tmp_path / "projects.tar") == {(target, "slash_expansion")}


@pytest.mark.parametrize(
    ("rewards", "harness_error", "agent_error", "skill_ok", "outcome"),
    [
        ({"one": 1}, None, None, True, "pass"),
        ({"one": 1, "two": 0}, None, None, True, "fail"),
        (None, {"stage": "old release"}, None, True, "verifier_error"),
        ({"one": 0}, None, "agent timed out", True, "agent_error"),
        ({"one": 1}, None, None, False, "skill_check_error"),
    ],
)
def test_reward_and_errors_are_separate(
    tmp_path, rewards, harness_error, agent_error, skill_ok, outcome
):
    logs = tmp_path / "verifier"
    logs.mkdir()
    (logs / ".exit").write_text("0\n")
    if rewards is not None:
        (logs / "reward.json").write_text(json.dumps(rewards))
    if harness_error is not None:
        (logs / "harness_error.json").write_text(json.dumps(harness_error))
    with tarfile.open(tmp_path / "verifier.tar", "w") as archive:
        archive.add(logs, arcname="verifier")

    result = container._verifier_result(
        tmp_path / "verifier.tar",
        {"agent_error": agent_error, "skill_check_passed": skill_ok},
    )
    assert result.details["outcome"] == outcome
    assert result.details.get("rewards") == rewards
    assert result.status == ("completed" if outcome in ("pass", "fail") else "error")


async def test_running_agent_cannot_receive_verifier_files(tmp_path, monkeypatch):
    client = SimpleNamespace(
        get_workflow_handle=lambda *a, **kw: SimpleNamespace(
            describe=AsyncMock(
                return_value=SimpleNamespace(
                    status=WorkflowExecutionStatus.RUNNING,
                    close_time=None,
                )
            )
        )
    )
    monkeypatch.setattr(container.activity, "client", lambda: client)
    docker = AsyncMock()
    monkeypatch.setattr(container, "docker", docker)
    manager = container.TrialContainers(
        image="fixture",
        endpoint=None,
        task=Path("ignored"),
        helpers=Path("ignored"),
        plugin=Path("ignored"),
        skill_command="temporal:temporal-developer",
        artifact_root=tmp_path,
        agent_seconds=5,
        verifier_seconds=5,
        cpus=2,
        memory_mb=8192,
        allow_internet=True,
    )
    trial = container.Trial("fixture", "exact-run", tmp_path, None)
    with pytest.raises(RuntimeError, match="has not closed"):
        await manager._grade_closed(GradeRequest(agent_id="agent"), trial, {})
    docker.assert_not_called()


async def test_model_relay_uses_host_auth_and_enforces_the_model():
    from aiohttp import ClientSession, web
    from aiohttp.test_utils import TestServer

    received = []

    async def upstream(request):
        received.append((request.headers["Authorization"], await request.json()))
        return web.Response(text="event: message_stop\n\n", content_type="text/event-stream")

    app = web.Application()
    app.router.add_post("/v1/messages", upstream)
    async with TestServer(app) as server:
        endpoint = ModelEndpoint(
            str(server.make_url("")).rstrip("/"), "fixture-host-token", None, False
        )
        relay, url = await endpoint.relay("127.0.0.1", "127.0.0.1")
        denied, denied_url = await endpoint.relay("127.0.0.1", "127.0.0.2")
        try:
            async with ClientSession() as client:
                async with client.post(
                    url + "/v1/messages",
                    json={"model": "other"},
                ) as response:
                    assert response.status == 400
                async with client.post(
                    denied_url + "/v1/messages",
                    json={"model": CLAUDE_MODEL},
                ) as response:
                    assert response.status == 403
                async with client.post(
                    url + "/v1/messages",
                    json={"model": CLAUDE_MODEL},
                    headers={"Authorization": "Bearer fixture-sandbox"},
                ) as response:
                    assert response.status == 200
                    assert await response.text() == "event: message_stop\n\n"
        finally:
            await relay.cleanup()
            await denied.cleanup()
    assert received == [("Bearer fixture-host-token", {"model": CLAUDE_MODEL})]
