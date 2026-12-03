# Agent experiment

Run a two-case, two-variant experiment with two repetitions. A deterministic calculator agent
takes an optional startup offset. The baseline reports the exact sum and the offset variant
adds one. Both use the same evaluator, which scores whether the reported sum is correct.

Start a local Temporal server with `just temporal`. Then run this from the repository root:

```bash
bazel run //python/examples/agent_experiment:run
```

The command starts a Worker, runs the experiment, and prints all eight results as JSON. The
baseline passes with a score of `1` and the offset variant fails with a score of `0`. The example needs no model credentials.

See [Run an agent experiment](../../../docs/guides/evals.md#run-an-agent-experiment)
for worker setup and the result contract.
