"""Check the selected turn's CSV conversion inside Docker."""

from __future__ import annotations

import json

from examples.agent_experiment.sandbox import WorkspaceUnavailable, read_csv_output
from temporal_agent_kit import agent
from temporal_agent_kit.evals import EvaluatorInput, EvaluatorResult, PassFail

_EXPECTED_ROWS = [
    {"item": "notebook", "amount": 12},
    {"item": "pen", "amount": 5},
    {"item": "folder", "amount": 25},
]


@agent.activity_evaluator_defn(pass_fail=True)
async def check_json_rows(evaluation: EvaluatorInput) -> EvaluatorResult:
    try:
        output = await read_csv_output(evaluation.turn_id)
    except WorkspaceUnavailable:
        return EvaluatorResult(
            status="error",
            reasoning="The selected turn's Docker workspace is unavailable.",
        )

    if output["status"] == "missing":
        return _failed("The sandbox did not contain sales.json.")
    if output["status"] == "invalid":
        return _failed("sales.json must be a regular UTF-8 file of at most 64 KiB.")

    try:
        rows = json.loads(output["output"])
    except ValueError:
        return _failed("sales.json could not be decoded as JSON.")
    if rows != _EXPECTED_ROWS:
        return _failed(
            "sales.json does not match the expected rows, values, and order."
        )
    return EvaluatorResult(
        status="completed",
        value=1,
        verdict=PassFail.PASS,
        reasoning="sales.json contains all expected rows in input order.",
    )


def _failed(reason: str) -> EvaluatorResult:
    return EvaluatorResult(
        status="completed", value=0, verdict=PassFail.FAIL, reasoning=reason
    )


@agent.eval_suite_defn
class CsvToJsonEvals:
    evaluators = (check_json_rows,)
