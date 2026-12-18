# Experiment progress stream: watch an experiment run, and stop it

> Status: **built**: the workflow, the server routes, and the console. Builds on the `AgentExperiment` workflow
> (`python/temporal_agent_kit/evals/agent_experiment.py`) and the Workflow Stream the agent
> events ride ([`agentevent-workflow-stream.md`](../internal/agentevent-workflow-stream.md)).

## The problem

An experiment runs a matrix of trials, each an agent session followed by an eval suite run, and
reports nothing until every trial has finished. The console polls the experiment and shows
"The experiment reports its trials when every one has finished." For a matrix of hundreds of
trials that is a long wait with no signal: no sense of how far along it is, how long is left,
what it is costing, or whether it is working at all.

That last one matters most. A user who could see 100% of the first 50 trials failing, with 800
to go, would stop the experiment: something is wrong with the agent, the suite or the setup, and
every further trial spends time and money to confirm it. Today they cannot see it, and if they
cancel the workflow anyway they lose every trial that did finish, because a cancelled
`AgentExperiment` returns no result.

So an experiment should:

- publish its progress as it runs: each trial's agent starting and ending, its eval suite
  starting, and the trial's result as soon as it is scored;
- accept a request to stop, end the trials in flight, and still return a result that lists
  every trial;
- run its trials in an order that makes a partial result a fair sample of the whole.

The console then shows partial results in the panes it already has, an estimate of the time left
and of the final cost, and a stop button.

## Decisions

| | Decided |
| --- | --- |
| Stopping | A `stop_experiment` Update on `AgentExperiment`. Temporal cancellation keeps its meaning: abort, no result. |
| Trials in flight at a stop | Stopped, not drained, by cancelling the trial's agent or eval suite child workflow. See [How a trial stops its agent](#how-a-trial-stops-its-agent). |
| Trials in the result | All of them, each with an outcome that is one of a union of types, so no trial holds an error beside a result. |
| Trial order | Repetition first, then task, variants innermost, so a partial result is a balanced sample. |
| What a finished trial publishes | Its whole `ExperimentTrialResult`, so the console's existing panes compute partial results unchanged. |
| History growth | Accepted for now; see [Cost](#cost). |
| Evaluator token cost, a `contract/` schema, automatic stop rules | Out of scope. Automatic stop rules are [future work](#future-work-automatic-stop-rules). |

## The event stream

The experiment workflow gets a `WorkflowStream` with one topic, typed like the agent's
`turn_events`:

```python
EXPERIMENT_EVENTS_TOPIC = "experiment_events"


class TrialRef(BaseModel):
    index: int  # the trial's 1-based position in the result, as in its child workflow IDs
    task_id: str
    variant_id: str
    repetition: int


class ExperimentStarted(BaseModel):
    type: Literal["experiment_started"] = "experiment_started"
    trials: int
    max_concurrency: int


class TrialAgentStarted(BaseModel):
    type: Literal["trial_agent_started"] = "trial_agent_started"
    trial: TrialRef
    agent_execution: WorkflowExecution


class TrialAgentEnded(BaseModel):
    type: Literal["trial_agent_ended"] = "trial_agent_ended"
    trial: TrialRef
    error: str | None  # the TrialAgentFailed error, when the agent failed


class TrialEvalStarted(BaseModel):
    type: Literal["trial_eval_started"] = "trial_eval_started"
    trial: TrialRef
    eval_execution: WorkflowExecution


class TrialEnded(BaseModel):
    type: Literal["trial_ended"] = "trial_ended"
    trial: TrialRef
    outcome: TrialOutcome  # scored (verdict, checks, usage and cost), failed, or stopped


class ExperimentStopping(BaseModel):
    type: Literal["experiment_stopping"] = "experiment_stopping"
    stop: ExperimentStop
    in_flight: int
    not_started: int


class ExperimentEnded(BaseModel):
    type: Literal["experiment_ended"] = "experiment_ended"
    outcome: Literal["completed", "stopped"]


class ExperimentEvent(BaseModel):
    timestamp: datetime  # workflow.now() at publish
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
```

The eval suite's end and the trial's end are one event. Between them the trial only prices the
suite's usage in a short activity, and a separate event would tell a watcher nothing it could act
on. A trial whose agent fails publishes `trial_agent_ended` with its error and then `trial_ended`;
it never publishes `trial_eval_started`.

Every event is published from the experiment workflow itself: the trials are its own child
workflows and activity, so no activity publishes and no publish Signal is sent.

### Who reads it

The server adds `GET /api/experiments/{workflow_id}/events?from_offset=N`, a server-sent event
stream like `/api/attach`, each frame carrying its `resume_offset`. A watcher that opens a running
experiment reads from offset 0 and so replays everything so far; the matrix is fixed, so the log
is bounded and is never truncated, and no snapshot query is needed beside it. A closed experiment's events can
still be read: the stream client drains a closed run through the stream's poll Query, as long
as its history is retained and a worker serves the Query. The console reads a closed
experiment's result as it does today, so it needs the events only while the experiment runs.

The console folds the events into its view of the experiment, client-side, with no state on the
server:

- **Partial results.** Each `trial_ended` adds a trial to the list the Results, Scores and Cost
  panes already compute from (`experimentStats.ts`), so they fill in as the experiment runs.
- **Progress.** Trials finished, in flight and not started, by variant.
- **Time left.** `not finished ÷ (finished ÷ elapsed)`, where elapsed runs from
  `experiment_started`. Throughput already accounts for `max_concurrency`, which a mean trial
  duration does not. Shown once a few trials have finished.
- **Cost so far and projected.** The sum of each trial's `usage` cost, and that sum's mean per
  trial times the trials not finished. It counts the agent's tokens only, as trial cost does
  today: evaluator tokens are not yet recorded.

## Stopping

```python
class StopExperimentRequest(BaseModel):
    reason: str | None = None  # shown with the stopped experiment, such as "every trial failing"


class ExperimentStop(BaseModel):
    reason: str | None
    requested_at: datetime


class StopExperimentAck(BaseModel):
    already_stopping: bool
    in_flight: int
    not_started: int
```

`stop_experiment` is an Update on `AgentExperiment`. When it is handled, in one workflow task:

1. The experiment records the stop. The first stop's reason sticks; a later one is acknowledged
   with `already_stopping: true`.
2. No trial that has not started will start. Each trial waiting on the concurrency semaphore
   checks the stop once it gets a slot and ends as `not_run`.
3. Every trial in flight is stopped: the child workflow it is waiting on, its agent or its eval
   suite run, is cancelled. A trial that is starting one cancels it as soon as it has started.
   A trial already pricing its usage is left to finish, and ends `finished`.
4. `experiment_stopping` is published, and the Update returns its ack.

The workflow then waits for the stopped trials to settle, publishes their `trial_ended` events
and `experiment_ended`, and returns the result. The `stop` is also written to a new
`EXPERIMENT_STOP_MEMO`, so the experiment list shows "Stopped" without reading the result.

A stop that arrives after the last trial has finished is acknowledged and changes nothing.

The server adds `POST /api/experiments/{workflow_id}/stop` with an optional reason, and the
console a stop button on a running experiment, with a confirmation that says how many trials are
in flight and how many will not run.

### The result

Every trial in the matrix appears, in matrix order, with its outcome. The outcome is a union
discriminated by `status`, one type per state a trial can end in, so a trial cannot hold an error
beside a result of the same step:

```python
class TrialNotRun(BaseModel):
    status: Literal["not_run"] = "not_run"


class TrialAgentFailed(BaseModel):
    status: Literal["agent_failed"] = "agent_failed"
    agent: WorkflowExecution | None  # None: the agent never started
    error: str


class TrialEvalFailed(BaseModel):
    status: Literal["eval_failed"] = "eval_failed"
    agent: WorkflowExecution
    eval: WorkflowExecution | None  # None: the suite never started
    error: str


class TrialScored(BaseModel):
    status: Literal["scored"] = "scored"
    agent: WorkflowExecution
    eval: WorkflowExecution
    result: EvalSuiteResult  # result.source is the turn it scored
    usage: TrialUsage | None
    usage_error: str | None  # why there is no usage


class TrialStopped(BaseModel):
    status: Literal["stopped"] = "stopped"
    agent: WorkflowExecution
    eval: WorkflowExecution | None  # set when the stop came while the suite ran


TrialOutcome = Annotated[
    TrialNotRun | TrialAgentFailed | TrialEvalFailed | TrialScored | TrialStopped,
    Field(discriminator="status"),
]


class ExperimentTrialResult(BaseModel):
    trial: TrialRef
    outcome: TrialOutcome


class AgentExperimentResult(BaseModel):
    experiment_id: str
    experiment_run_id: str
    trials: list[ExperimentTrialResult]
    stop: ExperimentStop | None = None  # None when every trial ran
```

The agent's turn is not recorded apart: a trial's agent runs one turn, and a scored trial's
`result.source` names it. A scored trial's usage stays two optional fields rather than a union of
its own. A timeout is an `error` like any other failure, with a message that says so.

The console counts a scored trial by its verdict or a check, an agent failure as a fail, and an
eval failure by its policy. It leaves stopped and not-run trials out of every rate and count;
a stopped trial costs its variant's mean, and a trial that never ran costs nothing.

### How a trial stops its agent

By cancelling the agent's child workflow. There is no stop Update on Agent Kit agent workflows:
an agent has the `close` signal, and it drains, waiting for the running turn to finish
(`agent_workflow.py`, "CLOSE MUST DRAIN"). A trial's agent is mid-turn for its whole life, so
`close` would not stop it until the turn ended or hit the trial timeout. Since #365 a cancelled
agent ends every tool and model call in flight with its own cancellation event
(`tool_cancelled`, `model_interaction_ended` with `cancelled: true`), so a stopped trial's
trajectory says what was cut off. The agent workflow ends as Cancelled.

Two alternatives were set aside. The `interrupt_turn` Update proposed on
`mid-turn-agent-interrupts` (`docs/design/turn-interrupt.md`), followed by `close`, would end the
turn cleanly, but it waits on that design being built in both SDKs, and a stopped trial is not
scored, so a clean end buys little. A new protocol-level `stop` Update on every agent would be a
second way to cancel a workflow. The trial can switch to `interrupt_turn` if it lands.

Trials start their agent and eval suite with `WAIT_CANCELLATION_COMPLETED`, not `TRY_CANCEL`, so
a stop waits for each cancelled workflow to close before the trial reports `stopped`. With
`TRY_CANCEL` the experiment returned at once and the parent close policy terminated the agents
before they handled the cancellation, so none of their cancellation events were published.

## Trial order

Today the matrix runs task by task: every variant and repetition of the first task, then the
next. The first hundred trials can all be one task, so a partial pass rate describes that task
and not the agent, and one variant can be well ahead of another.

Trials start in this order instead:

```python
launch_order = (
    (task, variant, repetition)
    for repetition in range(1, request.repetitions + 1)
    for task in request.tasks
    for variant in request.variants
)
```

At any point the finished trials cover the tasks evenly and the variants advance together, so
partial results compare variants fairly. Each trial's `index`, its child workflow IDs and its
place in the result stay the matrix position they are today; only the order they start in
changes.

## Cost

Publishing costs the experiment nothing in history: it is in-workflow, so nothing beyond the
trials' own events is recorded. Watching does cost: each watcher's long-poll is an Update whose
reply, the events it returns, is recorded in the experiment's history. A watcher that follows an
experiment from start to end therefore adds every trial's result to history once more, plus
whatever it replays on reconnecting. An eval result with large observations (an LLM judge's
reasoning) is a few KB, so a matrix of a thousand trials and two watchers can add several MB.

That is accepted for now. If experiment histories grow too large, the options are a lighter
`trial_ended` that carries the verdict, check outcomes and cost while the console reads the full
result from the eval suite's workflow, and continuing the experiment as new partway through a
large matrix.

## Future work: automatic stop rules

The stream gives a person the signal to stop an experiment. The same signal could stop it
without one: a rule given with the experiment, such as "stop when more than 90% of the first 50
trials fail" or "stop when the cost passes $20", checked by the workflow after each trial and
applied through the same stop path, with the rule as the stop's reason. Not part of this design:
it needs its own decisions about what a rule can read (verdicts, one check, cost, errors) and how
it is declared. Leave a `TODO` at the point where the workflow records a finished trial.

## Phases

1. **Workflow.** The stream, the events, the launch order, `stop_experiment`, trial outcomes,
   `stop` on the result and its memo. Tests on the time-skipping environment: the events in
   order for a small matrix, the launch order, a stop with trials in flight and trials not
   started, a stop after the last trial, Temporal cancellation unchanged.
2. **Server.** The events route and the stop route, with route tests. Both are registered
   ahead of `GET /api/experiments/{workflow_id:path}`, which would otherwise match them, so a
   workflow ID that itself ends in `/events` or `/stop` cannot be read through the detail route.
   The stop route reads the stop's reason from an optional body, answers 409 when the run has
   closed, including one that closes while the Update is sent, and each listed experiment gains
   `stop` from `EXPERIMENT_STOP_MEMO`.
3. **Console.** The stream replacing the poll for a running experiment, partial results in the
   panes, progress, time left and cost, the stop button, and stopped experiments in the list.
   The open experiment alone is followed, resuming from its last offset when it is opened again;
   `state/experimentProgress.ts` folds the events and computes the figures. Time left is measured
   to the latest event rather than the wall clock, so it holds still between events. Projected
   cost uses each agent variant's mean, as a stopped trial's cost does, rather than one mean
   across variants.

## Files

- `python/temporal_agent_kit/evals/agent_experiment_events.py`: the event stream protocol: the
  topic, `TrialRef`, the events and their envelope, and the trial result and stop the events
  carry.
- `python/temporal_agent_kit/evals/agent_experiment.py`: the workflow, its input and result, its
  memo keys, and the `stop_experiment` Update: publishing, launch order, handling a stop.
- `python/temporal_agent_kit/evals/__init__.py`: the new public types.
- `python/temporal_agent_kit/web/experiments.py`, `web/app.py`: the routes, the stop memo in
  `ExperimentRun`.
- `typescript/apps/ui/src/lib/api/types.ts`, `state/experiments.svelte.ts`,
  `state/experimentProgress.ts`, `components/evals/*`: the hand-written types, the stream
  subscription, the fold, the panes.
- `docs/guides/evals.md`: watching and stopping an experiment.
