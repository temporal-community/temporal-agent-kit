# Evaluate a Claude Code workspace in Docker

Claude Code uses the Claude Agent SDK integration to read `/workspace/sales.csv`
and write `/workspace/sales.json` in Docker. The experiment runs one task with
one variant. After the agent workflow closes, an evaluator Activity reads
`sales.json` from the same container and checks that it contains the expected rows
in input order, with numeric amounts. The task supplies those rows as
`expected_output`, which the experiment passes to the evaluator.

## Run locally

Start Docker and run `just temporal` in a separate terminal. In the shell
running the example, set `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN`.

```sh
bazel run //python/examples/claude_csv_eval:run
```

The runner builds from a public Python base image and mounts the sample CSV
read-only. Use `--image IMAGE` to reuse an image with Claude Code and Python
installed. The runner removes the container after the experiment.

Look in `trials[0].eval_result.results.check_json_rows` for the verdict, reasoning,
and a bounded excerpt of the output file when it can be decoded. The expected
output is the ordered list of notebook, pen, and folder rows with amounts
`12`, `5`, and `25`. Missing, malformed, and mismatched files fail the check.
An error accessing the container appears as an incomplete eval.
