# CSV-to-JSON agent experiment

One case asks a Pydantic AI agent to convert `/workspace/sales.csv` to
`/workspace/sales.json` in Docker. The agent must write one object per data row
in input order, with amounts as JSON numbers. The experiment runs that case once
for each system prompt.

| Variant | Prompt behavior |
| --- | --- |
| `baseline` | Follows the task with minimal guidance. |
| `validate_before_writing` | Checks the rows, order, and field types before writing. |
| `string_amount_control` | Keeps numeric-looking fields as strings. This should fail the check. |

Pydantic AI Harness supplies the Docker workspace and its built-in filesystem
tools. Each trial gets its own container, retained for two hours after the turn
finishes. After the agent workflow closes, the Activity evaluator uses the turn ID
to reopen the same container and compares `sales.json` with the expected rows.

A missing, malformed, or incorrect JSON file fails the check. An expired
or removed container produces an evaluator error and an `incomplete` verdict.

## Run the experiment

Start Docker and run `just temporal` in one terminal. Set `OPENAI_API_KEY` in
the terminal where you run the example. From the repo root:

```sh
docker pull python:3.13-slim
bazel run //python/examples/pydantic_docker:run
```

Each invocation starts a Worker on its own task queue, runs the three variants,
evaluates their output, and prints the result as JSON before exiting. The evaluator
expects these rows:

```json
[
  {"item": "notebook", "amount": 12},
  {"item": "pen", "amount": 5},
  {"item": "folder", "amount": 25}
]
```

The result includes the experiment's Workflow ID and Run ID, with one row per variant.
Each row contains its suite verdict in `eval_result.verdict`, the score and reason in
`eval_result.results.check_json_rows`, and the exact source in `agent_turn`.

Set `CSV_EXPERIMENT_MODEL` to override the default OpenAI model. Set
`CSV_EXPERIMENT_RETENTION_SECONDS` to change the retention period from 7200
seconds. The agent and evaluator need access to the same Docker daemon. Docker
removes the container when the retention period ends, even if the Worker has
already exited.

## Run the end-to-end test

The test uses Docker and local Temporal with a scripted model. It exercises
the three variants, built-in filesystem tool calls, scoring after each agent closes,
and container expiry without model credentials.

```sh
bazel test //python/tests/examples/pydantic_docker:test_csv_experiment \
  --test_env=PATH --test_env=HOME
```

For plain pytest, set `AGENT_KIT_TEST_DOCKER=1` to enable the Docker tests.
