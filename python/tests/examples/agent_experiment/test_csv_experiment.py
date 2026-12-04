"""Test CSV artifact scoring and reopening a trial's Docker workspace."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator
from subprocess import run
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from examples.agent_experiment import conversion, evaluators
from examples.agent_experiment.evaluators import CsvToJsonEvals
from examples.agent_experiment.run import PROMPTS, make_worker, plugins, run_experiment
from examples.agent_experiment.sandbox import (
    WorkspaceUnavailable,
    prepare_csv_workspace,
    read_csv_output,
    retain_csv_workspace,
)
from pydantic_ai.messages import ModelMessage, ModelRequest, ToolReturnPart
from pydantic_ai.models.function import (
    AgentInfo,
    DeltaToolCall,
    DeltaToolCalls,
    FunctionModel,
)
from temporal_agent_kit.evals.trajectory_activities import TrajectoryActivities
from temporalio.client import WorkflowExecutionStatus
from temporalio.testing import WorkflowEnvironment

requires_docker = pytest.mark.skipif(
    os.environ.get("AGENT_KIT_TEST_DOCKER") != "1",
    reason="Set AGENT_KIT_TEST_DOCKER=1 to run Docker tests.",
)


async def test_csv_eval_fails_when_json_integer_exceeds_decoder_limit(monkeypatch):
    limit = sys.int_info.str_digits_check_threshold
    oversized_amount = "9" * (limit + 1)
    monkeypatch.setattr(
        evaluators,
        "read_csv_output",
        AsyncMock(
            return_value={
                "status": "saved",
                "output": f'[{{"item":"notebook","amount":{oversized_amount}}}]',
            }
        ),
    )
    previous_limit = sys.get_int_max_str_digits()
    try:
        sys.set_int_max_str_digits(limit)
        outcome = await evaluators.check_json_rows.activity([], "csv-turn")
    finally:
        sys.set_int_max_str_digits(previous_limit)

    assert (outcome.status, outcome.verdict, outcome.value) == ("completed", "fail", 0)
    assert outcome.reasoning == "sales.json could not be decoded as JSON."


async def _convert_csv(
    messages: list[ModelMessage], info: AgentInfo
) -> AsyncIterator[str | DeltaToolCalls]:
    instructions = info.instructions or ""
    (variant_id,) = [name for name, prompt in PROMPTS.items() if prompt in instructions]
    last = messages[-1]
    parts = last.parts if isinstance(last, ModelRequest) else []
    result = next((part for part in parts if isinstance(part, ToolReturnPart)), None)
    if result is None:
        yield {
            0: DeltaToolCall(
                name="read_file",
                json_args='{"path":"sales.csv"}',
                tool_call_id="read-sales",
            )
        }
    elif result.tool_name == "read_file":
        assert "notebook,12" in result.content
        assert "pen,5" in result.content
        assert "folder,25" in result.content
        rows = [
            {"item": "notebook", "amount": 12},
            {"item": "pen", "amount": 5},
            {"item": "folder", "amount": 25},
        ]
        if variant_id == "string_amount_control":
            for row in rows:
                row["amount"] = str(row["amount"])
        yield {
            0: DeltaToolCall(
                name="write_file",
                json_args=json.dumps(
                    {"path": "sales.json", "content": json.dumps(rows)}
                ),
                tool_call_id="write-sales",
            )
        }
    else:
        yield "The conversion is done."


async def _remove_workspace(turn_id: str) -> None:
    await asyncio.to_thread(
        run,
        ["docker", "rm", "--force", f"agent-kit-csv-{turn_id.replace('-', '')}"],
        capture_output=True,
    )


@requires_docker
async def test_experiment_runs_all_prompts_and_reopens_each_closed_trials_workspace(
    monkeypatch,
):
    monkeypatch.setattr(
        conversion,
        "CSV_AGENT",
        conversion.conversion_agent(FunctionModel(stream_function=_convert_csv)),
    )
    task_queue = "csv-experiment-test"
    async with (
        asyncio.timeout(100),
        await WorkflowEnvironment.start_local(plugins=plugins()) as env,
        make_worker(env.client, task_queue),
    ):
        result = await run_experiment(env.client, task_queue)
        assert len(result.runs) == 3
        source_turns = []
        try:
            for row in result.runs:
                assert row.agent_turn is not None
                turn = await TrajectoryActivities(env.client).capture_trajectory(
                    row.agent_turn
                )
                source_turns.append(turn.turn_id)

            assert len(set(source_turns)) == 3
            assert [row.variant_id for row in result.runs] == [
                "baseline",
                "validate_before_writing",
                "string_amount_control",
            ]
            for row, verdict in zip(result.runs, ("pass", "pass", "fail"), strict=True):
                assert (row.case_id, row.repetition) == ("sales-csv", 1)
                assert row.agent_error is None
                assert row.eval_error is None
                assert row.agent_output == {"text": "The conversion is done."}
                assert row.eval_result.source == row.agent_turn
                assert row.eval_result.verdict == verdict
                assert row.eval_result.results["check_json_rows"].value == (
                    1 if verdict == "pass" else 0
                )

                agent_run = env.client.get_workflow_handle(
                    row.agent_turn.workflow_id, run_id=row.agent_turn.run_id
                )
                assert (
                    await agent_run.describe()
                ).status == WorkflowExecutionStatus.COMPLETED
                rerun = await env.client.execute_workflow(
                    CsvToJsonEvals.run,
                    row.agent_turn,
                    id=f"rerun-{row.variant_id}",
                    task_queue=task_queue,
                )
                assert rerun == row.eval_result
        finally:
            for turn_id in source_turns:
                await _remove_workspace(turn_id)

        unavailable = await env.client.execute_workflow(
            CsvToJsonEvals.run,
            result.runs[0].agent_turn,
            id="removed-workspace",
            task_queue=task_queue,
        )
        assert unavailable.verdict == "incomplete"
        outcome = unavailable.results["check_json_rows"]
        assert outcome.error_kind == "reported"
        assert outcome.value is None
        assert (
            outcome.reasoning == "The selected turn's Docker workspace is unavailable."
        )


@requires_docker
async def test_workspace_expires_after_the_turn_is_marked_finished(monkeypatch):
    monkeypatch.setenv("CSV_EXPERIMENT_RETENTION_SECONDS", "1")
    turn_id = str(uuid4())
    await prepare_csv_workspace(turn_id)
    try:
        await asyncio.sleep(1)
        assert (await read_csv_output(turn_id))["status"] == "missing"
        await retain_csv_workspace(turn_id)
        async with asyncio.timeout(10):
            while True:
                try:
                    await read_csv_output(turn_id)
                except WorkspaceUnavailable:
                    break
                await asyncio.sleep(0.2)
        with pytest.raises(WorkspaceUnavailable):
            await read_csv_output(turn_id)
    finally:
        await _remove_workspace(turn_id)
