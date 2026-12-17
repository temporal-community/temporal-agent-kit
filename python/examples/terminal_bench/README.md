# Terminal-Bench agent experiment

Compare Claude model variants on ten published Terminal-Bench 4.1 tasks.
The [loader](workspaces.py) reads each task's `instruction.md` into a reusable
experiment task. The [runner](run.py) groups the tasks into a dataset and supplies
`to_coding_message` as the experiment's `task_adapter`. The adapter sends the
instructions and the workspace ID to the [coding agent's](workflow.py) `solve`
handler. The [Claude SDK connector](sandbox.py) starts Claude Code and its built-in
tools inside the trial container. The container image layers the Claude CLI onto
the task's published environment image, preserving the working directory and
dependencies from the task's Dockerfile. Claude Code calls the Anthropic API from
the container.
Agent Kit records model interactions and tool calls on the turn. After the
agent workflow closes, the [eval suite](evaluators.py) copies each task's
declared artifacts to the same absolute paths in a fresh, offline verifier container.
The published verifier supplies the reward that the suite uses to score the trial.

Run these commands from the Agent Kit repository root.

```sh
git clone --depth 1 --branch v4.1.0 https://github.com/harbor-framework/terminal-bench.git /tmp/terminal-bench
curl -fL https://github.com/harbor-framework/terminal-bench/releases/download/v4.1.0/prebuilt-images.json -o /tmp/terminal-bench-images.json
bazel run //python/examples/terminal_bench:run -- /tmp/terminal-bench --image-manifest /tmp/terminal-bench-images.json --plan
```

For a live run, start Docker and set `ANTHROPIC_API_KEY`. The runner starts its
own local Temporal dev server and worker. The key is available to Claude Code and
the tools it launches in the task container.

```sh
bazel run //python/examples/terminal_bench:run -- /tmp/terminal-bench --image-manifest /tmp/terminal-bench-images.json
```

Docker pulls the official digest-pinned `linux/amd64` images as needed. Use an
amd64 host when comparing scores from verifiers that measure runtime.

Use `--task cargo-flight-dispatch` for a two-trial smoke run. Repeat `--model`
to specify different Claude models. The runner prints the location of the trial
artifacts, verifier logs, and experiment result. Use `--output` to save the result
JSON at a specific path. The `--plan` command can run without credentials or Docker.
