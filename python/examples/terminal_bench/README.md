# Terminal-Bench agent experiment

Compare Claude model variants on ten published Terminal-Bench 4.1 tasks.
The [loader](run.py) reads each task's `instruction.md` into a reusable
experiment task. The [runner](run.py) groups the tasks into a dataset and supplies
`to_coding_message` as the experiment's `task_adapter`. The adapter sends the
instructions and the workspace ID to the [coding agent's](workflow.py) `solve`
handler. The [Claude SDK connector](docker.py) starts Claude Code and its built-in
tools inside the trial container. The container image layers the Claude CLI onto
the task's published environment image, preserving the working directory and
dependencies from the task's Dockerfile. Claude Code calls the Anthropic API from
the container.
Agent Kit records model interactions and tool calls on the turn. After the
agent workflow closes, the [eval suite](evaluators.py) copies each task's
declared artifacts to the same absolute paths in a fresh, offline verifier container.
The published verifier supplies the reward that the suite uses to score the trial.

## Run from Python

From the Agent Kit repository root, download the pinned task definitions and image manifest.

```sh
git clone --depth 1 --branch v4.1.0 https://github.com/harbor-framework/terminal-bench.git /tmp/terminal-bench
curl -fL https://github.com/harbor-framework/terminal-bench/releases/download/v4.1.0/prebuilt-images.json -o /tmp/terminal-bench-images.json
```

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
    MODELS,
    TASKS,
    build_experiment,
    load_task_images,
    load_tasks,
    run_experiment,
)

dataset = Path("/tmp/terminal-bench")
task_ids = list(TASKS)
tasks = load_tasks(dataset, task_ids)
images = load_task_images(Path("/tmp/terminal-bench-images.json"), task_ids)
experiment = build_experiment(tasks, list(MODELS))

logs = Path(mkdtemp(prefix="terminal-bench-results-"))
print(f"Trial logs will be saved to {logs}", flush=True)
result = asyncio.run(run_experiment(experiment, dataset, logs, images))
output = logs / "experiment.json"
output.write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")
print(f"Experiment result saved to {output}")
PYTHON
```

Set `task_ids = ["cargo-flight-dispatch"]` for a two-trial smoke run.
Pass a different list of Claude model IDs to `build_experiment` to compare other
models.
