# Parameterized eval suites for agent experiments

> Status: **built** in the SDK, the experiment workflow, and the server routes. The console
> shows the new criteria and per-task suites in a follow-up (see [Console](#console)). Builds on
> `AgentExperiment` (`python/temporal_agent_kit/evals/agent_experiment.py`) and the experiment
> progress stream ([`experiment-progress-stream.md`](experiment-progress-stream.md)).

Eval suites take typed parameters declared by the suite. Experiment tasks pick a suite and supply
its parameters. This replaces the check-name `expectations` overrides first proposed in
[PR #356](https://github.com/temporalio-labs/temporal-agent-kit/pull/356) and keeps that PR's
per-task suite selection.

## Context

PR #356 first made two changes to `AgentExperiment`.

- **Per-task suites.** `AgentExperimentInput.eval_suite` became `default_eval_suite`, and each
  `ExperimentTask` could set its own `eval_suite`.
- **Expectations.** Each task could set `expectations`, a map from check name to a rule (`AtMost`
  or the new `Equals`). Each expectation replaced the selected suite's `passes` rule for that
  check.

Per-task suites can already express everything expectations do, because a different rule is just
a different suite. Expectations only save writing a near-copy of a suite. They do it by letting
the caller rewrite a suite's checks from outside, which causes these problems:

- **A suite name stops saying what was checked.** Two tasks that both ran `ShortAnswerEvals` may
  have been judged by different rules, or even different kinds of rule.
- **Errors surface late.** An unknown check name is caught inside the child suite, after the agent
  trial has run, once per variant and repetition. A rule that doesn't fit the evaluator's value
  shows up only as an `ERROR` check.
- **The types get awkward.** There's a private `_EvalSuiteInput` in a public workflow signature,
  two result fields (`threshold` and `expected_value`), and a ban on `Equals(None)`.

This design keeps the convenience but leaves the suite in control. A suite declares what can be
tuned, and a task supplies values for it.

## Goals, anti-goals, and later work

Goals:

- **Reuse a suite with different criteria** without copying it, such as a tighter word limit or a
  per-task expected answer.
- **The suite owns its contract.** It declares which values are tunable, with types and defaults.
  A suite name plus its recorded params says exactly how a trial was judged.
- **Catch mistakes before trials start.** In Python code, a type checker catches them. From the
  API, the web route catches them. Either way it happens before any agent runs.
- **One wire format: names plus JSON.** Experiments can then be declared in code, over HTTP, from
  the console, or from a task catalog.
- **Suites can live anywhere.** A suite whose worker polls its own task queue can still score an
  experiment's tasks.

Anti-goals, ruled out on purpose:

- **Params can't add, remove, or disable checks.** A suite always runs the same checks.
- **No experiment-level params.** Tasks supply params; the suite's defaults fill the rest.
- **No runtime type checks a type checker already makes.** A criterion that references an
  ill-typed field, such as `AtMost` on an `int | None` param, is a pyright error. The decorator
  doesn't repeat that check when the class is defined.

Later work, wanted but not in this change:

- **The console's views of the new features** (see [Console](#console)).
- **Task catalogs and a params form in the console.** The design leaves room for both (see
  [Future direction](#future-direction-task-catalogs)).

## Design overview

A suite subclasses `EvalSuite[P]`, where `P` is its params model. Its criteria refer to `P`'s
fields, and the suite fills them in when it runs. A task names the suite and supplies a `P`
instance.

```python
from temporal_agent_kit import agent
from temporal_agent_kit.evals import (
    AgentVariant, AtMost, Check, Equals, EvalSuite, EvalSuiteParams, ExperimentBuilder,
)

class ShortAnswerParams(EvalSuiteParams):
    max_words: int = 60

class OrderJsonParams(EvalSuiteParams):
    max_words: int = 60
    expected_json: JsonValue  # no default: every task must supply it

@agent.eval_suite_defn
class ShortAnswerEvals(EvalSuite[ShortAnswerParams]):
    checks = (Check(reply_word_count, criterion=AtMost(ShortAnswerParams.max_words)),)

@agent.eval_suite_defn
class OrderJsonEvals(EvalSuite[OrderJsonParams]):
    checks = (
        Check(reply_word_count, criterion=AtMost(OrderJsonParams.max_words)),
        Check(reply_json, criterion=Equals(OrderJsonParams.expected_json)),
    )

experiment = (
    ExperimentBuilder(agent="SupportAgent", agent_task_queue="support",
                      default_eval_suite=ShortAnswerEvals)
    .variant(AgentVariant(id="baseline"))
    .task("brief_reply", handler="ask",
          payload={"text": "What is a Temporal Workflow?"},
          eval_params=ShortAnswerParams(max_words=20))
    .task("standard_reply", handler="ask",
          payload={"text": "What is a Temporal Activity?"})
    .task("order_summary", handler="ask",
          payload={"text": "Summarize order 123 as JSON."},
          eval_suite=OrderJsonEvals,
          eval_params=OrderJsonParams(
              expected_json={"order_id": 123, "status": "shipped"}))
    .build()  # -> AgentExperimentInput, suites as names
)
```

`brief_reply` and `standard_reply` both run `ShortAnswerEvals`, with limits of 20 and 60 words.
`order_summary` runs `OrderJsonEvals` with its own expected JSON. Passing `ShortAnswerParams` to
`order_summary` is a type error, and so is passing `OrderJsonParams` to a task on the default
suite. Leaving out `order_summary`'s `eval_params` fails in `build()`, before the experiment
starts, because `expected_json` is required.

The runtime flow:

- Python code builds experiments with the typed `ExperimentBuilder`, which takes only suite
  classes and turns them into names. HTTP callers send suite registry keys and JSON params, and
  the web route turns the keys into names. Both produce the same `AgentExperimentInput`, carrying
  suite names and JSON.
- Validation runs before any trial starts. Python callers get it in `build()`; the web route
  validates against each suite's published params schema.
- `AgentExperiment` passes each task's params through unread to the suite's child workflow, as
  part of `EvalSuiteInput`, on the task queue that suite's worker polls.
- The suite validates the params as `P`, fills in its criteria, runs its checks, and records the
  criteria it applied and the params it used in `EvalSuiteResult`.

## EvalSuiteParams

`EvalSuiteParams` (`evals/suite_params.py`) is a pydantic `BaseModel` base class for a suite's
params.

- **Frozen, strict, no extra fields.** The base sets `frozen=True`, `strict=True` and
  `extra="forbid"`, and `__pydantic_init_subclass__` rejects a subclass that turns any of them
  off. Frozen keeps the rule that check callables are deterministic and don't mutate their inputs.
  Strict means a value is never coerced: `true` or `"20"` never becomes the number 20.
- **Validated as JSON.** Params travel as plain JSON (`dict[str, JsonValue]`), so the suite and
  the builder both validate them with `model_validate_json`. Strict validation of a Python dict
  would reject an ISO date string for a `date` field; strict JSON validation accepts it, as it
  accepts `1` for a `float`.
- **Field access on the class returns a reference.** `ShortAnswerParams.max_words` returns
  `_ParamRef(ShortAnswerParams, "max_words")`. Access on an instance returns the value as usual.
  Type checkers see the field's type (`int`), so `AtMost(ShortAnswerParams.max_words)`
  type-checks with no stubs. A reference raises `TypeError` when it is used as a bool or as text,
  so it can't silently become the string `"_ParamRef(...)"`.
- **Required params.** A field with no default must be supplied by every task that uses the
  suite.
- **`NoParams`.** An empty subclass that rejects every param; it's what a suite without params
  uses.
- **Inheritance.** A params class can extend another. References to inherited fields are valid,
  and a subclass keeps its parent's defaults.

### How references attach

`__pydantic_init_subclass__`, pydantic's public hook, runs once a subclass is built and stores a
non-data descriptor on the class for each field. Its `__get__` returns the reference.

- **Instances keep their values.** A non-data descriptor loses to the instance's own `__dict__`,
  where pydantic stores field values.
- **Inherited defaults survive.** While pydantic builds a subclass it looks up each field's
  default with `getattr` on the new class, which would find the parent's descriptor. So the
  descriptor raises `AttributeError` until the class it is read through has its own
  `__pydantic_fields__`, and pydantic then copies the parent's field as usual.
- **One wart.** Overriding an inherited field, as in `class B(A): limit: int = 5`, makes pydantic
  warn that the field "shadows an attribute in parent". Behavior is correct; silencing the warning
  would take a global filter that hides real warnings on other models.

An earlier version subclassed pydantic's `ModelMetaclass` and answered class attribute lookups in
`__getattr__`. `ModelMetaclass` lives in `pydantic._internal`, and the package requires
`pydantic>=2.12` with no upper bound, so a pydantic release could break importing
`temporal_agent_kit.evals` without our locked CI noticing. The descriptor uses only public hooks.

## Parameterized suites: `EvalSuite[P]`

Every suite subclasses `EvalSuite[P]`, and `@agent.eval_suite_defn` reads `P` from the class
header. Suites that don't subclass `EvalSuite` are rejected.

```python
P = TypeVar("P", bound=EvalSuiteParams, default=NoParams)  # typing_extensions

class EvalSuite(Generic[P]): ...

@agent.eval_suite_defn
class PlainEvals(EvalSuite):  # EvalSuite[NoParams]
    checks = (Check(count_replies, criterion=AtMost(1)),)
```

- **Declared in the class header.** The params type is written in the class header rather than
  inferred from `checks`. Inference can't see params used only inside custom callables, and the
  header is where a reader looks.
- **Reading `P`.** The decorator reads `P` from `__orig_bases__`, which works on Python 3.11. A
  suite whose `P` is left as a bare TypeVar is an error.
- **Default is `NoParams`.** A bare `EvalSuite` means `EvalSuite[NoParams]`. This uses a TypeVar
  default (PEP 696) from `typing_extensions`, so it works on 3.11.
- **The decorator keeps its job.** `@agent.eval_suite_defn` still generates `run`, `evaluators`
  and the workflow definition. `EvalSuite` carries the type, and nothing else.
- **`checks` stays a static tuple.** Every run executes the same checks. The schema, the split
  between checks and observations, and evaluator registration don't change.

The decorator checks consistency when the class is defined:

- Every reference in `checks` must name a field of `P`, including inherited fields. A reference to
  another params class is an error.
- A custom criterion that takes `(value, params)` requires `P` to be something other than
  `NoParams`.

Pyright verifies the link between a task's suite and its params for every task the builder takes,
including tasks on the default suite:

```python
b = ExperimentBuilder(agent="SupportAgent", agent_task_queue="support",
                      default_eval_suite=ShortAnswerEvals)
payload = {"text": "What is a Temporal Workflow?"}

# OK: own suite, matching params
b.task("brief_reply", handler="ask", payload=payload,
       eval_suite=ShortAnswerEvals,
       eval_params=ShortAnswerParams(max_words=20))

# OK: default suite, its params
b.task("standard_reply", handler="ask", payload=payload,
       eval_params=ShortAnswerParams(max_words=60))

# Error: ShortAnswerEvals takes ShortAnswerParams, not OrderJsonParams
b.task("wrong_params", handler="ask", payload=payload,
       eval_suite=ShortAnswerEvals,
       eval_params=OrderJsonParams(expected_json={"order_id": 123}))

# Error: the default suite takes ShortAnswerParams
b.task("wrong_default", handler="ask", payload=payload,
       eval_params=OrderJsonParams(expected_json={"order_id": 123}))

# Error: PlainEvals takes NoParams
b.task("plain", handler="ask", payload=payload,
       eval_suite=PlainEvals,
       eval_params=ShortAnswerParams())

# Error: no overload takes a suite name
b.task("by_name", handler="ask", payload=payload,
       eval_suite="ShortAnswerEvals")
```

## Criteria and param references

The built-in criteria accept either a plain value or a reference, and the suite fills in each
reference before it runs its checks. References are filled in from the params' JSON form
(`model_dump(mode="json")`), so every criterion holds JSON values: an `Equals` on a `date` param
compares and records its ISO string.

- **`AtMost(limit)`** passes when a numeric value is at or below `limit`. The limit must be finite
  and not a bool.
- **`Equals(expected)`** passes when the value equals `expected` as JSON: objects match by key in
  any order, arrays match in order, numbers match by value, and booleans never match numbers. This
  is not Python equality, where `True == 1`: evaluators in other languages, such as TypeScript,
  must be able to reproduce it, and JSON has one number type, so `1` matches `1.0`. `Equals(None)`
  is allowed: with the criterion recorded in results (see [Results](#results)), `None` no longer
  has to mean "no criterion".
- **`Custom(fn, description=...)`** wraps a function that takes `(value)` or `(value, params)` and
  returns whether the check passes. `description` is required and must not be blank: results and
  the console show it instead of the function, whose name is just `<lambda>` for a lambda. Bare
  functions aren't accepted, so every criterion has a type that results can record. The decorator
  counts the function's arguments when the class is defined. The two-argument form gets the
  validated, frozen `P` instance. Annotate `params` on a `def` to get typing, because a lambda's
  argument is untyped.

```python
def no_banned_words(text: str, p: ToneParams) -> bool:
    return not any(word in text for word in p.banned_words)

@agent.eval_suite_defn
class ToneEvals(EvalSuite[ToneParams]):
    checks = (
        Check(reply_text, criterion=Custom(
            no_banned_words, description="Reply uses none of the banned words")),
    )
```

If filling in a criterion fails, for example an `AtMost` reference to a param that is `None`, the
suite fails before it captures the trajectory, with a non-retryable `InvalidEvalCriterion` error
naming the check. `ExperimentBuilder.build()` fills in every task's criteria too, so a Python
caller sees the same error before the experiment starts. A type checker already rejects such a
suite; these checks are the fallback for code that isn't type-checked.

## Suite input: `EvalSuiteInput`

Every suite workflow takes a single, public input type:

```python
class EvalSuiteInput(BaseModel):
    source: AgentTurn
    params: dict[str, JsonValue] | None = None  # None: the suite's defaults

    @classmethod
    def of(cls, source: AgentTurn, params: EvalSuiteParams | None = None) -> EvalSuiteInput: ...
```

- **One type for every caller.** Experiments, the web route that runs a suite against a turn, and
  direct callers all send it. `run` no longer takes a bare `AgentTurn`.
- **Typed construction through `of`.** `EvalSuiteInput.of(turn, ShortAnswerParams(max_words=20))`
  serializes typed params. `params` stays a plain JSON field rather than an overridden pydantic
  `__init__`, so the constructor and `model_validate` accept the same shapes.
- **Params pass through unread.** Callers outside Python can send any JSON object. The suite
  validates it as its own `P`.
- **Validation order.** The suite validates `params` as `P`, applying defaults, after it records
  its source memo, so a failed suite still shows which turn it was given, and before it captures
  the trajectory. Missing required params, unknown fields, or wrong types fail the suite with a
  non-retryable `InvalidEvalParams` error that names the fields.

`EvalSuiteInput` is deliberately not generic. If the data converter decoded params as each suite's
`P`, bad params would fail while Temporal decoded the workflow input, before any workflow code
ran: workflow task retries instead of a clean non-retryable error, and no source memo.

## Task queues

`AgentExperiment` starts each trial's suite as a child workflow. Without a task queue, a child
runs on its parent's queue, so a suite whose worker polls another queue would wait until the trial
timed out. The experiment input carries each suite's queue instead:

- `default_eval_task_queue` is the default suite's queue.
- `eval_task_queues` maps other suites' workflow types to their queues.
- A suite in neither runs on the experiment's own queue, so existing inputs behave as before.

A queue belongs to a suite, not a task, so it is set once per suite. In Python:

```python
ExperimentBuilder(
    agent="SupportAgent",
    agent_task_queue="support",
    default_eval_suite=ShortAnswerEvals,
    default_eval_task_queue="support-evals",  # optional
).eval_suite(RefundPolicyEvals, task_queue="billing-evals")  # optional, once per suite
```

The input rejects a queue for a suite no task uses, and `default_eval_task_queue` without a
default suite. The web route fills both fields in from the registry, which records each suite's
queue, so HTTP callers never name queues.

## Building experiments: `ExperimentBuilder`

Python code builds experiments through a typed builder that takes suite classes. Suite names
exist only on the wire, in `AgentExperimentInput`, which the workflow, the console and the API
share.

```python
D = TypeVar("D", bound=EvalSuiteParams, default=NoParams)  # the default suite's params

class ExperimentBuilder(Generic[D]):
    def __init__(self, *, agent: str, agent_task_queue: str,
                 default_eval_suite: type[EvalSuite[D]] | None = None,
                 default_eval_task_queue: str | None = None, ...) -> None: ...

    def eval_suite(self, suite: type[EvalSuite[Any]], *, task_queue: str) -> Self: ...
    def variant(self, variant: AgentVariant) -> Self: ...

    @overload  # runs the default suite
    def task(self, id: str, *, handler: str, payload: dict[str, JsonValue],
             eval_params: D | None = None) -> Self: ...
    @overload  # picks its own suite
    def task(self, id: str, *, handler: str, payload: dict[str, JsonValue],
             eval_suite: type[EvalSuite[P]], eval_params: P | None = None) -> Self: ...

    def build(self) -> AgentExperimentInput: ...
```

- **No string path in Python.** `task()` accepts only suite classes. The builder serializes each
  class as its workflow type name and each params instance as JSON.
- **Static checking covers every task.** The builder is generic over the default suite's params,
  so a task that runs the default suite is checked too.
- **`build()` validates the rest.** It validates each task's `eval_params` as its suite's `P`,
  which catches missing required params, and fills in each suite's criteria with them. It rejects
  two different suite classes with the same workflow type. Tasks with no suite, because none was
  given and there is no default, fail with a `ValidationError` that names their IDs.
- **The wire models stay with the workflow.** `ExperimentTask` and `AgentExperimentInput` live in
  `evals/agent_experiment.py` beside the workflow that reads them, and only `AgentVariant` is
  re-exported from `temporal_agent_kit.evals`. Code that builds them by hand gets no static
  checks; the web route validates them against published schemas, or else the suite does when it
  runs.

## Results

Each check result records the criterion it was judged by, with params filled in, and each suite
result records the params it used. `EvalSuiteResult` is schema version 2.

```python
class CustomCriterion(BaseModel):  # how Custom(fn, ...) is recorded
    operator: Literal["custom"]
    name: str          # the function's qualified name
    description: str   # what the function checks for

Criterion = Annotated[AtMost | Equals | CustomCriterion, Field(discriminator="operator")]

class CheckResult(BaseModel):
    outcome: CheckOutcome
    result: EvaluatorResult[JsonValue]
    criterion: Criterion
    error: str | None = None

class EvalSuiteResult(BaseModel):
    schema_version: Literal[2] = 2
    ...
    params: dict[str, JsonValue]   # defaults included; {} for NoParams
```

- **`criterion` replaces `threshold` and `expected_value`.** `threshold` is removed outright.
  `expected_value`, which an earlier version of #356 added, was never released. Every criterion
  records a typed entry, custom ones as `CustomCriterion`, so `criterion` is never `None` and a new
  criterion type needs no new field.
- **`params` makes a result self-describing.** Together with the suite name, it says exactly what
  a trial was judged against.

## Schema, registry, and web routes

A suite publishes its params schema, and the web routes use it to reject bad params before
anything starts.

- **Suite schema.** `eval_suite_schema` adds `"params"`, the JSON schema of `P`. For a `NoParams`
  suite it's an empty object that allows no properties. The examples' generated
  `*.schema.json` files are regenerated with `bazel run //python/examples/<example>:agents_update`.
  The registry contract references each suite's schema document by path rather than embedding it,
  so it needs no change.
- **Registry.** `EvalSuiteDescriptor` gains `params_schema`, read from the schema document.
- **`POST /api/experiments`.** The request names the default suite by registry key as
  `default_eval_suite`, matching `AgentExperimentInput`. It is optional when every task names its
  own. A task's `eval_suite` is a registry key too, and its `eval_params` are checked against that
  suite's params schema.
  - Each suite's task queue comes from the registry, and the experiment runs on the default
    suite's queue, or else the first task's suite's.
  - An unknown task suite returns 404 `unknown_eval_suite`, and a retired one 409
    `eval_suite_retired`, as for the default.
  - Params a schema refuses return 422 `invalid_eval_params`, naming each task and field.
  - Two registered suites with one workflow type on different queues return 422
    `eval_suite_conflict`: one experiment's queue map can't route both.
- **`POST /api/evals`.** Takes optional `params` for a stand-alone run, checked the same way.
- **JSON Schema validation.** The routes validate with `jsonschema`, a direct dependency of the
  `ui` extra that serves them. JSON Schema counts `2.0` as an integer where the strict suite
  doesn't, so such a value passes the route and fails the suite's trials with `InvalidEvalParams`:
  rejected, just later.
- **Experiment summary.** `ExperimentSummary.eval_suite` is the single suite name when every task
  resolves to the same suite, including when tasks name the default explicitly. It's `None` only
  when tasks really use different suites.

## Console

The console starts experiments with `default_eval_suite` and reads `CheckResult.criterion` and
`EvalSuiteResult.params` in its types. A follow-up PR adds the views:

- **Scores pane.** Show every criterion, read from `criterion`: today's "(max N)" for `AtMost`,
  the expected value for `Equals`, and a custom criterion's description.
- **Experiment overview.** List each task's suite and params.
- **New experiment form.** Choose a suite per task, and render a params form from the suite's
  schema.

## Future direction: task catalogs

Types help in Python code, but on the wire an experiment is suite names plus JSON. That keeps
tasks as data: they don't need to be deployed to a worker. Workers need only code: agents,
evaluators, and suites.

That leaves room for task catalogs that ship with the agent kit, such as Temporal Bench and
SWE-bench, which people opt into. A benchmark is many tasks that share one suite, each with its
own ground truth, and that ground truth is exactly what params hold.

```python
class SWEBenchParams(EvalSuiteParams):
    repo: str
    base_commit: str
    fail_to_pass: list[str]

swe_bench_lite = (
    TaskSet(name="swe-bench-lite", eval_suite=SWEBenchEvals)  # TaskSet[SWEBenchParams]
    .task("django-11099", handler=..., payload={...},
          eval_params=SWEBenchParams(...))
    ...
)
```

- **Type-checked once.** The catalog author gets the static guarantee once, where the set is
  defined. Anyone using the catalog later just picks sets or tasks by name.
- **Published in the registry.** The registry lists task sets next to agents and suites, and the
  console lets people pick sets or individual tasks.
- **Copied into the experiment.** The selected tasks are resolved and copied in full into
  `AgentExperimentInput` when the experiment starts. The experiment's history then records exactly
  what ran, even if the catalog changes, and the workflow never looks anything up. Large sets
  (SWE-bench has thousands of tasks) need the repo's large-payload offload, or chunking.
- **The agent's input is the gap.** A task's `handler` and `payload` must fit the agent being
  tested, which typing doesn't cover. Cross-agent benchmarks probably need a task set to define a
  standard input type, such as a coding task with repo, commit, and issue text, which agents opt
  into handling. The registry already publishes agent schemas, so it could check that an agent
  and a task set are compatible.

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| Task `expectations` that replace rules by check name (#356 as first written) | Callers can change what a suite checks, even the kind of rule. The contract is untyped, and errors appear only after the agent runs. |
| Per-task suites only, with no params | Fully expressive, but changing one threshold means copying a whole suite. |
| `checks` built by a function that takes params | Lets params add or remove checks, and makes the set of checks dynamic for schemas and registration. |
| Infer the params class from references in `checks` | Can't see params used only inside custom callables. Too implicit. |
| A separate `suite_params(Model)` reference helper | An extra concept. Field access on the class reads more naturally. |
| A `params = Model` class attribute | Type checkers can't tie a task's params to the suite. The generic base class can. |
| `eval_params: dict[str, JsonValue]` on Python tasks | No static checking, and typos surface only at validation. Typed `P` gives both. |
| One public `ExperimentTask[P]` whose suite is a class or a name | Python code could skip type checking by passing a name, and tasks on the default suite go unchecked. The builder keeps Python typed and leaves names to the wire. |
| `run(AgentTurn` or `EvalSuiteInput)` | Two input shapes just for compatibility. This change already breaks suite declarations, so one type is cleaner. |
| Making `EvalSuite` optional for suites with no params | Two ways to declare a suite. Requiring it everywhere is one rule. |
| A `ModelMetaclass` subclass for references | Depends on pydantic's internal package. The public subclass hook with a descriptor does the same. |
| A generic `EvalSuiteInput[P]` decoded by the data converter | Bad params would fail during input decoding, as workflow task retries with no clean error and no source memo. |
| Python equality for `Equals` | `True == 1` in Python, and other languages can't reproduce Python's rules. |
| A task queue per task | A queue belongs to a suite's worker. Per task, two tasks could disagree about one suite's queue. |
| Rejecting per-task suites on other queues | Avoids the hang but limits where suites can run. Carrying each suite's queue removes the limit. |
| Checking `AtMost` reference types when a suite is defined | Pyright already rejects them; callers are expected to type-check. |

## Compatibility and migration

This is a breaking change, with no deprecation period or compatibility shims: the project has no
compatibility requirement yet, so old names and fields are removed, not kept.

| Change | Who is affected | Migration |
| --- | --- | --- |
| Suites must subclass `EvalSuite` | Every suite, including the examples | `class X:` becomes `class X(EvalSuite):`, or `EvalSuite[SomeParams]` |
| `Check(passes=...)` renamed to `criterion=` | Every suite, including the examples | Rename the keyword; wrap custom functions in `Custom(fn, description=...)` |
| Suite `run` takes `EvalSuiteInput` | Code that starts suites directly, and the web route that runs a suite on a turn | `EvalSuiteInput(source=turn)`, or `EvalSuiteInput.of(turn, params)` |
| Python builds experiments with `ExperimentBuilder` | Python code that constructs `AgentExperimentInput` or `ExperimentTask` | Use the builder |
| `AgentExperimentInput.eval_suite` renamed to `default_eval_suite` | Stored or handwritten experiment inputs | Rename the field; the old name no longer loads |
| `POST /api/experiments` `eval_suite` renamed to `default_eval_suite` | HTTP callers and the console | Rename the field |
| `CheckResult.threshold` removed | Readers of results, including the console | Read `criterion` |
| Suite schema gains `params` | Generated example schemas | Regenerate with `agents_update` |
| Suites still running during the upgrade | Suite workflows started with a bare `AgentTurn` | They fail to decode on new workers. Suites are short-lived, so drain them before upgrading, or accept those failures. |
| Old suites receiving new input during a rolling deploy | An `AgentExperiment` on a new worker starting a suite on an old worker | The old suite can't decode `EvalSuiteInput`. Deploy suites and experiments together. |

## Open questions

- **Equivalent in the TypeScript SDK.** Does the TypeScript SDK need parameterized suites now, or
  later? Today it has no eval suite API, only console types.
- **Large task sets.** Is the large-payload offload enough for catalog-sized experiment inputs, or
  do they need chunking?

## Files

- `python/temporal_agent_kit/evals/suite_params.py`: `EvalSuiteParams`, `NoParams`, references,
  and JSON encoding and decoding.
- `python/temporal_agent_kit/evals/eval_workflow.py`: `EvalSuite`, the criteria, `EvalSuiteInput`,
  results, and `@agent.eval_suite_defn`.
- `python/temporal_agent_kit/evals/experiment_builder.py`: `ExperimentBuilder`.
- `python/temporal_agent_kit/evals/agent_experiment.py`: the wire models, task queue routing, and
  the workflow.
- `python/temporal_agent_kit/web/experiments.py`, `web/evals.py`, `web/registry.py`, `web/app.py`:
  the routes and params schema validation.
- Tests: `python/tests/plugin/test_agent_experiment.py`, `test_evaluators.py`,
  `python/tests/web/test_experiment_routes.py`, `test_eval_routes.py`.
