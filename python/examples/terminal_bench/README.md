# Terminal-Bench agent experiment

Compare Claude model variants on nine published Terminal-Bench 4.1 tasks. The
[agent workflow](workflow.py) uses `AgentKitClaudeSDKClient` to run Claude Code on the
worker host. An [Activity tool](docker_tools.py) runs the agent's commands in each
trial's Docker workspace.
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

For a live run, start Docker. Set `ANTHROPIC_BASE_URL` to the base URL of the
Anthropic-compatible endpoint and `ANTHROPIC_AUTH_TOKEN` to its bearer token. The
runner starts its own local Temporal dev server and worker.

```sh
bazel run //python/examples/terminal_bench:run -- /tmp/terminal-bench --image-manifest /tmp/terminal-bench-images.json
```

Docker pulls the official digest-pinned `linux/amd64` images as needed. Use an
amd64 host when comparing scores from verifiers that measure runtime.

Use `--task cargo-flight-dispatch` for a two-trial smoke run. Repeat `--model`
to specify different Claude models. The runner prints the location of the trial
artifacts, verifier logs, and experiment result. Use `--output` to save the result
JSON at a specific path. The `--plan` command can run without credentials or Docker.
