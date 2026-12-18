"""Eval runs: the eval suite workflows a server starts or finds, listed through Temporal visibility.

An eval run is a workflow of an eval suite in the server's registry, on that suite's task queue,
whoever started it: the server, a client's own code, or an experiment. Each run records the turn it
evaluates in its ``EVAL_SOURCE_MEMO`` memo, and its verdict in ``EVAL_VERDICT_MEMO`` as it
completes, so one visibility query lists every run with its source and verdict. Nothing indexes runs by the session they evaluate, so the server lists runs but cannot
list one session's runs.
"""

from __future__ import annotations

import uuid
from typing import Literal, TypeGuard, get_args

from jsonschema import Draft202012Validator
from pydantic import BaseModel, JsonValue, ValidationError
from temporalio.client import (
    Client,
    WorkflowExecution,
    WorkflowExecutionStatus,
    WorkflowFailureError,
)
from temporalio.exceptions import ActivityError, ApplicationError, ChildWorkflowError
from temporalio.service import RPCError, RPCStatusCode

from temporal_agent_kit.evals import (
    EVAL_SOURCE_MEMO,
    EVAL_VERDICT_MEMO,
    AgentTurn,
    EvalSuiteInput,
    EvalSuiteResult,
)
from temporal_agent_kit.web.registry import AgentRegistry, EvalSuiteDescriptor
from temporal_agent_kit.web.sessions import (
    MAX_PAGE_SIZE,
    InvalidPageToken,
    decoded_page_token,
    encoded_page_token,
    quoted,
)


Verdict = Literal["pass", "fail", "incomplete", "unscored"]

UNREADABLE_RESULT = "UnreadableResult"
"""The failure type of a completed run whose result does not validate as ``EvalSuiteResult``."""


class EvalRun(BaseModel):
    """One eval run, as the run list shows it."""

    workflow_id: str
    run_id: str
    workflow_type: str
    # The suite's key in the registry.
    suite: str
    created_at: float
    closed_at: float | None
    execution_status: str
    closed: bool
    # The turn the run evaluates, from its memo. ``None`` until the run's first workflow task
    # records it.
    source: AgentTurn | None
    # The suite's verdict, from its memo. ``None`` until the run completes.
    verdict: Verdict | None = None


class EvalRunPage(BaseModel):
    """One page of eval runs, newest first."""

    evals: list[EvalRun]
    # Pass back as ``page_token`` for the next page; ``None`` on the last one.
    next_page_token: str | None


class EvalRunFailure(BaseModel):
    """Why a run closed without a result: its error's type and message."""

    type: str
    message: str


class EvalRunDetail(BaseModel):
    """One run with its outcome: both ``None`` while it runs."""

    run: EvalRun
    result: EvalSuiteResult | None = None
    failure: EvalRunFailure | None = None


class EvalSuiteRetired(ValueError):
    """A start of a suite that is retired."""

    def __init__(self, key: str) -> None:
        super().__init__(
            f"{key!r} is retired: its runs are still listed, but no new ones start. Register it "
            "again to run it."
        )


class UnknownSession(LookupError):
    """A start on a workflow that is not a session of a registered agent, or does not exist."""

    def __init__(self, workflow_id: str) -> None:
        super().__init__(f"No session {workflow_id!r} of a registered agent.")


class InvalidEvalParams(ValueError):
    """Eval params that do not fit the suite's published params schema."""


def eval_params_errors(suite: EvalSuiteDescriptor, params: dict[str, JsonValue]) -> list[str]:
    """Why ``params`` do not fit ``suite``'s params schema: empty when they do. The suite
    validates them again, strictly, when it runs."""
    if suite.params_schema is None:
        return [f"{suite.key!r} publishes no params schema"]
    validator = Draft202012Validator(suite.params_schema)
    return [
        f"{error.json_path}: {error.message}"
        for error in sorted(validator.iter_errors(params), key=lambda error: error.json_path)
    ]


def eval_runs_query(registry: AgentRegistry) -> str:
    """The visibility query matching every run of ``registry``'s eval suites.

    Each suite is matched on its workflow type and task queue together, as sessions are. Child
    runs are included, so an experiment's evaluations list too.
    """
    return " OR ".join(
        f"(WorkflowType = {quoted(suite.workflow_type)} AND TaskQueue = {quoted(suite.task_queue)})"
        for suite in registry.eval_suites
    )


async def start_eval_run(
    temporal: Client,
    registry: AgentRegistry,
    suite: EvalSuiteDescriptor,
    *,
    session_id: str,
    turn_number: int,
    params: dict[str, JsonValue] | None = None,
) -> EvalRun:
    """Start ``suite`` on turn ``turn_number`` of ``session_id``'s current run.

    ``session_id`` must be a session of one of ``registry``'s agents, matched on workflow type and
    task queue as the session list matches them. The suite checks the turn itself and fails when
    it has not completed. Raises :class:`InvalidEvalParams` for ``params`` the suite's params
    schema refuses.
    """
    if suite.retired:
        raise EvalSuiteRetired(suite.key)
    if params is not None and (errors := eval_params_errors(suite, params)):
        raise InvalidEvalParams(f"Invalid eval params for {suite.key!r}: " + "; ".join(errors))
    try:
        session = await temporal.get_workflow_handle(session_id).describe()
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            raise UnknownSession(session_id) from exc
        raise
    agent = registry.by_workflow_type(session.workflow_type)
    if agent is None or agent.task_queue != session.task_queue:
        raise UnknownSession(session_id)
    source = AgentTurn(workflow_id=session_id, run_id=session.run_id, turn_number=turn_number)
    handle = await temporal.start_workflow(
        suite.workflow_type,
        EvalSuiteInput(source=source, params=params),
        id=f"eval-{uuid.uuid4()}",
        task_queue=suite.task_queue,
    )
    execution = await handle.describe()
    # The memo is written by the run's first workflow task, which may not have run yet.
    return _eval_run(execution, suite, source, None)


async def list_eval_runs(
    temporal: Client,
    registry: AgentRegistry,
    *,
    page_size: int,
    page_token: str | None = None,
) -> EvalRunPage:
    """One page of ``registry``'s eval runs, newest first, from a single visibility call."""
    if not registry.eval_suites:
        return EvalRunPage(evals=[], next_page_token=None)
    executions = temporal.list_workflows(
        eval_runs_query(registry),
        page_size=min(max(page_size, 1), MAX_PAGE_SIZE),
        next_page_token=decoded_page_token(page_token),
    )
    try:
        await executions.fetch_next_page()
    except RPCError as exc:
        # The query is ours, so an invalid argument is the token the caller passed.
        if page_token is not None and exc.status == RPCStatusCode.INVALID_ARGUMENT:
            raise InvalidPageToken("page_token is not a page token this server returned.") from exc
        raise
    runs = [
        _eval_run(execution, suite, await _source(execution), await _verdict(execution))
        for execution in executions.current_page or []
        if (suite := registry.eval_suite_of_type(execution.workflow_type)) is not None
    ]
    return EvalRunPage(evals=runs, next_page_token=encoded_page_token(executions.next_page_token))


async def get_eval_run(
    temporal: Client, registry: AgentRegistry, workflow_id: str, run_id: str | None = None
) -> EvalRunDetail | None:
    """The run ``run_id`` under ``workflow_id``, or its latest run, with its result or failure;
    ``None`` when it is not a run of one of ``registry``'s eval suites. A workflow ID can hold
    several runs, as when a caller reuses one, so a listed run is read by both."""
    handle = temporal.get_workflow_handle(workflow_id, run_id=run_id)
    try:
        execution = await handle.describe()
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            return None
        raise
    suite = registry.eval_suite_of_type(execution.workflow_type)
    if suite is None or execution.task_queue != suite.task_queue:
        return None
    run = _eval_run(execution, suite, await _source(execution), await _verdict(execution))
    if execution.status is WorkflowExecutionStatus.RUNNING:
        return EvalRunDetail(run=run)
    closed = temporal.get_workflow_handle(
        workflow_id, run_id=execution.run_id, result_type=EvalSuiteResult
    )
    try:
        result = await closed.result(follow_runs=False)
    except WorkflowFailureError as exc:
        return EvalRunDetail(run=run, failure=run_failure(exc.cause))
    except ValidationError as exc:
        # A suite built against another release of the Kit returns another result shape.
        return EvalRunDetail(
            run=run,
            failure=EvalRunFailure(
                type=UNREADABLE_RESULT,
                message=f"This run's result is not an EvalSuiteResult this server can read "
                f"({exc.error_count()} validation errors). The suite that ran it was built "
                "against another release of the Agent Kit.",
            ),
        )
    return EvalRunDetail(run=run, result=result)


async def _source(execution: WorkflowExecution) -> AgentTurn | None:
    try:
        return await execution.memo_value(EVAL_SOURCE_MEMO, None, type_hint=AgentTurn)
    except (TypeError, ValueError, ValidationError):
        return None


def _is_verdict(value: object) -> TypeGuard[Verdict]:
    return value in get_args(Verdict)


async def _verdict(execution: WorkflowExecution) -> Verdict | None:
    try:
        verdict = await execution.memo_value(EVAL_VERDICT_MEMO, None, type_hint=str)
    except (TypeError, ValueError):
        return None
    return verdict if _is_verdict(verdict) else None


def _eval_run(
    execution: WorkflowExecution,
    suite: EvalSuiteDescriptor,
    source: AgentTurn | None,
    verdict: Verdict | None,
) -> EvalRun:
    status = execution.status
    return EvalRun(
        workflow_id=execution.id,
        run_id=execution.run_id,
        workflow_type=execution.workflow_type,
        suite=suite.key,
        created_at=execution.start_time.timestamp(),
        closed_at=execution.close_time.timestamp() if execution.close_time else None,
        execution_status=status.name if status is not None else "UNSPECIFIED",
        closed=status is not WorkflowExecutionStatus.RUNNING,
        source=source,
        verdict=verdict,
    )


def run_failure(cause: BaseException) -> EvalRunFailure:
    # A capture that fails fails the run through its Activity: report the capture's own error.
    while isinstance(cause, (ActivityError, ChildWorkflowError)) and cause.cause is not None:
        cause = cause.cause
    if isinstance(cause, ApplicationError):
        return EvalRunFailure(type=cause.type or type(cause).__name__, message=cause.message)
    return EvalRunFailure(type=type(cause).__name__, message=str(cause))
