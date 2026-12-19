"""The events an ``AgentExperiment`` publishes on its Workflow Stream, under
``EXPERIMENT_EVENTS_TOPIC``, and the trial outcomes and stop they carry."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from temporal_agent_kit.evals.eval_workflow import EvalSuiteResult
from temporal_agent_kit.evals.trial_usage import TrialUsage

__all__ = [
    "EXPERIMENT_EVENTS_TOPIC",
    "ExperimentEnded",
    "ExperimentEvent",
    "ExperimentStarted",
    "ExperimentStop",
    "ExperimentStopping",
    "ExperimentTrialResult",
    "TrialAgentEnded",
    "TrialAgentStarted",
    "TrialEnded",
    "TrialEvalStarted",
    "TrialAgentFailed",
    "TrialEvalFailed",
    "TrialNotRun",
    "TrialOutcome",
    "TrialRef",
    "TrialScored",
    "TrialStopped",
    "WorkflowExecution",
]

EXPERIMENT_EVENTS_TOPIC = "experiment_events"
"""The Workflow Stream topic an experiment publishes its ``ExperimentEvent``s on."""


class WorkflowExecution(BaseModel):
    """An exact Temporal Workflow execution."""

    workflow_id: str
    run_id: str


class TrialRef(BaseModel):
    """Which trial in the matrix."""

    # The trial's one-based position in the result, as in its child workflow IDs.
    index: int
    task_id: str
    variant_id: str
    repetition: int
    # A UUID generated for this trial. It replaces every ``TRIAL_UUID`` in its variant's start
    # data and its eval suite params, and the suite's evaluators receive it as ``trial_uuid``.
    trial_uuid: str


class TrialNotRun(BaseModel):
    """The trial had not started when the experiment stopped."""

    status: Literal["not_run"] = "not_run"


class TrialAgentFailed(BaseModel):
    """The agent failed or ran past the trial's timeout, so nothing was scored."""

    status: Literal["agent_failed"] = "agent_failed"
    # ``None`` when the agent never started.
    agent: WorkflowExecution | None
    error: str


class TrialEvalFailed(BaseModel):
    """The agent completed its turn, but the eval suite failed or ran past the trial's timeout."""

    status: Literal["eval_failed"] = "eval_failed"
    agent: WorkflowExecution
    # ``None`` when the suite never started.
    eval: WorkflowExecution | None
    error: str


class TrialScored(BaseModel):
    """The eval suite scored the agent's turn, including a turn whose handler reported an error.
    The turn it scored is ``result.source``."""

    status: Literal["scored"] = "scored"
    agent: WorkflowExecution
    eval: WorkflowExecution
    result: EvalSuiteResult
    # The agent's model usage as the suite reported it, priced. ``None`` with ``usage_error``
    # when it could not be priced or the suite reported none.
    usage: TrialUsage | None
    usage_error: str | None


class TrialStopped(BaseModel):
    """The experiment stopped while the trial's agent or eval suite ran, and cancelled it."""

    status: Literal["stopped"] = "stopped"
    agent: WorkflowExecution
    # Set when the stop came while the suite was starting or running.
    eval: WorkflowExecution | None


TrialOutcome = Annotated[
    TrialNotRun | TrialAgentFailed | TrialEvalFailed | TrialScored | TrialStopped,
    Field(discriminator="status"),
]
"""How a trial ended, by ``status``."""


class ExperimentTrialResult(BaseModel):
    """One trial and how it ended."""

    trial: TrialRef
    outcome: TrialOutcome


class ExperimentStop(BaseModel):
    """A request to stop an experiment, as the experiment recorded it."""

    reason: str | None
    requested_at: datetime


class ExperimentStarted(BaseModel):
    type: Literal["experiment_started"] = "experiment_started"
    trials: int
    max_concurrency: int


class TrialAgentStarted(BaseModel):
    type: Literal["trial_agent_started"] = "trial_agent_started"
    trial: TrialRef
    agent_execution: WorkflowExecution


class TrialAgentEnded(BaseModel):
    """The trial's agent completed its turn, or failed. A stopped agent publishes none: its
    trial's ``trial_ended`` says it stopped."""

    type: Literal["trial_agent_ended"] = "trial_agent_ended"
    trial: TrialRef
    # The trial's ``TrialAgentFailed.error`` when the agent failed.
    error: str | None


class TrialEvalStarted(BaseModel):
    type: Literal["trial_eval_started"] = "trial_eval_started"
    trial: TrialRef
    eval_execution: WorkflowExecution


class TrialEnded(BaseModel):
    """A trial ended, or was stopped. A trial that never ran publishes nothing."""

    type: Literal["trial_ended"] = "trial_ended"
    trial: TrialRef
    outcome: TrialOutcome


class ExperimentStopping(BaseModel):
    type: Literal["experiment_stopping"] = "experiment_stopping"
    stop: ExperimentStop
    in_flight: int
    not_started: int


class ExperimentEnded(BaseModel):
    type: Literal["experiment_ended"] = "experiment_ended"
    outcome: Literal["completed", "stopped"]


class ExperimentEvent(BaseModel):
    """One event on an experiment's ``EXPERIMENT_EVENTS_TOPIC``."""

    # The experiment's workflow time when it published the event.
    timestamp: datetime
    event: Annotated[
        ExperimentStarted
        | TrialAgentStarted
        | TrialAgentEnded
        | TrialEvalStarted
        | TrialEnded
        | ExperimentStopping
        | ExperimentEnded,
        Field(discriminator="type"),
    ]
