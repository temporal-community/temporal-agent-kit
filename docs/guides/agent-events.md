# Evaluate agent sessions

An eval suite evaluates an agent session using the retained events through a completed turn.
Evaluators receive that history as a read-only `AgentEvents` view over the agent tree's
native `AgentEvent` envelopes.

## Run an eval suite

Import `EvaluatorInput` and `EvaluatorResult` from `temporal_agent_kit`. Declare an async
evaluator with the signature `(EvaluatorInput) -> EvaluatorResult`.

- `@agent.evaluator_defn` runs the evaluator inline as Workflow code inside the eval suite.
  It follows Workflow rules: it must be deterministic, and it does any I/O, such as model
  calls, through Activities it starts. Use it for checks computed from the events alone, or
  for multi-step evals where each step should be retried and recorded separately.
- `@agent.activity_evaluator_defn` runs the whole evaluator in one Activity, retried as a unit.
  Use it to call a model or service directly.

Both decorators accept `name=` to override the function name used as the suite result key.
An Activity evaluator uses that name under `agentkit.eval.` and exposes its Activity body
as `.activity`. Calling the decorated evaluator from Workflow code schedules that Activity.

Group evaluators into a suite with `@agent.eval_suite_defn`. Register the suite in the
worker's `workflows` list and pass its evaluators to `AgentKitPlugin` on the client.
This registers the capture Activity and any Activity-backed evaluators.

```python
from temporal_agent_kit import agent
from temporal_agent_kit.plugin import AgentKitPlugin


@agent.eval_suite_defn
class HelloEvals:
    evaluators = (reply_is_brief, request_type)


plugin = AgentKitPlugin(evaluators=HelloEvals.evaluators)
```

The caller selects the suite by starting `HelloEvals.run`. To host several suites on one
worker, pass their combined evaluator lists to the plugin. A suite can evaluate turns from
several agent types. Pass an `AgentTurn` containing
the source `workflow_id`, `run_id`, and `turn_number`. Capture reads the specified run
even if the Workflow ID has been reused. If the turn hasn't completed, capture fails with
`TurnNotCompleted` before reading the stream. The Kit captures the retained events through that turn
once, runs the suite's evaluators, and returns an `EvalSuiteResult` with the outcome
of each evaluator keyed by name. When External Storage is configured, the Temporal SDK applies
the configured size threshold and driver selection to the trajectory and
scores. Payloads below the threshold stay inline in Workflow history. For offloaded
payloads, history contains a native claim check and the SDK retrieves the data.
The capture ends at the requested turn's `TurnEnded` marker. The evaluator input carries the
native `turn_id`, and `evaluation.events` exposes the full capture, including earlier turns.
The merger uses dispatch and reply events to keep child turns in order, including nested subagents.
The capture Activity retries a source read that ends before the retained offset and fails
if it cannot establish the selected source turn's start and end. If only subagent events
are missing, the suite runs on the available evidence after any capture retries.

Use `evaluation.turn_events` for the requested turn, including the subagent events merged
between its start and end. Use `evaluation.turn_events.source_events` for the events emitted
by the agent whose turn you selected, or `evaluation.events.source_events` for that agent's
events across the capture. To select another agent in the capture, use
`evaluation.events.for_agent(subagent_id)`.
See the [OpenAI Hello evaluators](../../python/examples/openai_hello/evaluators.py).

Before filtering events, use `evaluation.turn_events.missing_subagent_turns` to check for
missing child evidence in the selected turn, or `evaluation.events.missing_subagent_turns`
to check the full capture. Each entry identifies a subagent and its own turn number when
its turn start or end is missing. An evaluator that needs those events can return an error
with that reason. Evaluators that only need source events can still score.

If your agent uses Continue-As-New, carry its `WorkflowStreamState` and turn numbering into
the successor run to evaluate earlier turns using that run's ID.

An evaluator can return `skipped` or `error` with a reason. The Kit sets
`error_kind="reported"` when an evaluator returns an error. If an evaluator raises,
returns an invalid result, or cannot load, the Kit records `error_kind="execution"`
and includes the exception type in the reason. Activity failures follow the Activity's
retry policy before becoming results. The runner still returns the other evaluators' results.

An execution error is final for that eval run. After deploying a fix, start the suite
again for the same `AgentTurn` while the source stream still retains it.

## Inspect a retrieved trajectory

```python
from collections.abc import Iterable

from temporal_agent_kit import AgentEvents
from temporal_agent_kit.agent_protocol import AgentEvent, ReplyDelta, ToolErrorEvent


def inspect_reply(
    trajectory: Iterable[AgentEvent], agent_id: str, turn_id: str, message_id: str
) -> None:
    events = AgentEvents(trajectory)
    turn = events.for_agent(agent_id).for_turn(turn_id)
    message = turn.for_message(message_id)

    print(message.reply_text)
    for item in message.of_type(ReplyDelta).all:
        if isinstance(item.event, ReplyDelta):
            print(item.event.text)
    print(turn.total_usage.input_tokens)

    print(len(message.of_type(ToolErrorEvent).all))
```

## Choose the events to inspect

- `all` gives you the original envelopes with their agent, turn, message, and timestamp.
  `of_type(...)` returns an `AgentEvents` view and chains with other filters. Use
  `.all` on the view to read the matching envelopes in stream order and `.event`
  on an envelope to read its payload. Treat the shared envelopes and payloads as read-only.
- `for_agent(id)` selects events emitted by an exact agent ID.
- `for_turn(id)` and `for_message(id)` match envelope IDs exactly. A child dispatched during
  a root turn has its own turn ID. To inspect all agents in a merged trajectory, use the
  original view. A single turn can contain several inbound messages.
- `handler_messages` gives accepted handler inputs and successful outputs in stream order.
  Each entry carries its `direction` (`"input"` or `"output"`), original structured
  `payload`, and agent, turn, and message IDs. Use `for_message(id).handler_messages`
  to inspect one request and its output.
- `replies` lists every successful handler completion with its envelope, including
  structured outputs. `reply_text` reads the string `text` field from the sole completion.
  It returns `None` if no such field or completion is present and raises `ValueError` if
  several replies completed. Use `ReplyDelta` payloads to inspect streamed text separately.

## Inspect tools, usage, and diagnostics

- Use `of_type(ToolErrorEvent)` for tool failures or `of_type(ToolEndEvent)` for
  completed tool calls and their outputs.
- `model_call_count` counts observed model starts. `total_usage` sums each field reported by
  every observed completion, across all agents in the current view. A missing count is
  `None`, and a reported zero stays zero. With no completions, a completion missing usage
  altogether, or a start that has yet to end in the view, all totals are unknown.
  `total_tokens` uses the provider's own totals.
- `errors` lists handler, tool, and automatic approval evaluation error messages in stream
  order. `close_reason` returns the sole observed close reason, or `None` if there is none.
  Select one agent when several closed.
