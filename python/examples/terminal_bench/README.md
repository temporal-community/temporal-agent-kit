# Terminal-Bench agent experiment

Compare two Claude model variants on Cargo Flight Dispatch from Terminal-Bench v4.1.0.
The [loader](run.py) reads the task's `instruction.md` into a reusable
experiment task. The [runner](run.py) adds the task to a dataset and supplies
`to_coding_message` as the experiment's `task_adapter`. The adapter sends the
instructions and the workspace ID to the [coding agent's](workflow.py) `solve`
handler. The [Claude SDK connector](docker.py) starts Claude Code and its built-in
tools inside the trial container. The container image layers the Claude CLI onto
the task's published environment image, preserving the working directory and
dependencies from the task's Dockerfile. Claude Code calls the Anthropic API from
the container.
Agent Kit records model interactions and tool calls on the turn. After the
agent workflow closes, the [eval suite](evaluators.py) copies the task's
declared artifacts to the same absolute paths in a fresh, offline verifier container.
The published verifier supplies the reward that the suite uses to score the trial.

## Task files and images

The [Cargo Flight Dispatch directory](tasks/cargo-flight-dispatch/) comes from the
[Terminal-Bench v4.1.0 release](https://github.com/harbor-framework/terminal-bench/releases/tag/v4.1.0)
at commit `4070d6cef56a7d20cb5dc98d5e10ada88a6b9440`. It contains
the upstream instructions, configuration, environment, tests, and solution.
See the [upstream license](TERMINAL-BENCH-LICENSE).

- `instruction.md` supplies the prompt for each experiment task.
- `task.toml` supplies the container resource limits, artifact paths, and verifier timeout.
- `environment/`, `tests/`, and `solution/` are included for reference. The runner
  uses the published environment and verifier images pinned in
  [prebuilt-images.json](prebuilt-images.json), which contains the release manifest entry
for this task. The runner starts the agent with access
  to the environment image and runs the verifier separately after the agent closes.

## Run from Python

From the Agent Kit repository root, run the example against the included task.

Start Docker, make sure `temporal` is on your PATH, and set `ANTHROPIC_API_KEY`.
The runner starts a local Temporal dev server and worker. Claude Code and its
tools can access the key inside the task container. Docker pulls the
digest-pinned `linux/amd64` images as needed. Use an amd64 host for verifiers
that measure runtime.

```sh
uv run --directory python --python 3.13 --locked --no-dev --extra claude-agent-sdk --extra experiments python - <<'PYTHON'
import asyncio
from pathlib import Path
from tempfile import mkdtemp

from examples.terminal_bench.run import (
    DATASET_DIR,
    MODELS,
    build_experiment,
    load_task_images,
    load_tasks,
    run_experiment,
)

dataset = DATASET_DIR
task_ids = ["cargo-flight-dispatch"]
tasks = load_tasks(dataset, task_ids)
images = load_task_images(dataset / "prebuilt-images.json", task_ids)
experiment = build_experiment(tasks, list(MODELS))

logs = Path(mkdtemp(prefix="terminal-bench-results-"))
print(f"Trial logs will be saved to {logs}", flush=True)
result = asyncio.run(run_experiment(experiment, dataset, logs, images))
output = logs / "experiment.json"
output.write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")
print(f"Experiment result saved to {output}")
PYTHON
```

Pass a different list of Claude model IDs to `build_experiment` to compare other
models.
