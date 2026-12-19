# Terminal-Bench dataset experiment

Run the `CodingAgent` on Cargo Flight Dispatch from a pinned Terminal-Bench
commit with two Claude model variants. The worker loads the original task through
`GitHubDatasetLoader`. `ExperimentBuilder.from_dataset` maps its `instruction.md`
into the agent's typed input. `CargoFlightDispatchEvals` registers for the task's
Harbor name.

The agent creates a named Modal sandbox from `AgentConfig.task_setup`. Pydantic
AI runs on the worker and its shell tool executes in that sandbox. The model
credentials stay on the worker. The experiment gives the agent and its
evaluator the same per-trial UUID.

After the agent workflow closes, the evaluator attaches to that sandbox,
restores the reference input data and reruns the submitted planner. It grades
the output against the converted upstream checks and terminates the sandbox
after scoring. Modal expires a sandbox if its trial ends before grading.
The [converted checks and fixtures](cargo_flight_dispatch/) come from
Terminal-Bench under the [upstream license](TERMINAL-BENCH-LICENSE).

The pinned reference selects one task because this example ships one converted
suite. Additional tasks need their own suite. This example uses a
single-container Modal workspace.

## Run from Python

Install and authenticate the Temporal and Modal CLIs, then set
`ANTHROPIC_API_KEY`. For an Anthropic-compatible gateway, set
`ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN` on the worker.

From the repository root:

```sh
uv run --directory python --python 3.13 --locked --no-dev --group examples --extra experiments python - <<'PYTHON'
import asyncio

from examples.terminal_bench.run import build_experiment, run_experiment

result = asyncio.run(run_experiment(build_experiment()))
print(result.model_dump_json(indent=2))
PYTHON
```

The worker uses a named Modal app, `tak-terminal-bench` by default. Set
`TAK_TERMINAL_BENCH_MODAL_APP` to use a different app.
