# Claude Temporal Developer efficacy experiment

This example runs the one-task AIF `v0-sonnet-medium` comparison on `fieldcase-parts-release`. Both arms get the pinned starter and original instruction and use `anthropic/claude-sonnet-5-5` at medium effort. The plugin arm loads the entire pinned public Claude plugin through the SDK and prefixes the instruction with `/temporal:temporal-developer`. The baseline has an empty Claude config and disabled user and project setting sources. The runner checks plugin discovery and the actual slash expansion in Claude's records.

| Checkout | Commit |
| --- | --- |
| `temporalio/skill-evals` (private) | `b82a37a88766520e7f299b128e4877685d7fc504` |
| `temporalio/claude-temporal-plugin` | `51bf87dafed0851eb2a679cd92773044841f14c7` |

## Linux namespace quick start

Use Linux x86-64 or arm64 with Python 3.12, uv, Bazel 9.3.0, Git with private repository access, curl, Bubblewrap, util-linux (`unshare`), and iproute2. The host must allow user and network namespaces. Use `AIF_NAMESPACE_APPARMOR_PROFILE` when the host provides an approved profile for these operations. On Coder with the existing Codex profile, set it to `codex-bwrap`.

From the repository root, bootstrap the harness and start a dedicated Temporal server. The bootstrap downloads the pinned Claude Code and Temporal CLI binaries and warms the offline Python dependency cache from the two workspaces.

```bash
bash python/examples/claude_aif_eval/prepare_namespace.sh .aif-local
.aif-local/verifier-fallback/bin/temporal server start-dev --ip 127.0.0.1 \
  --port 17233 --ui-port 18233 --db-filename "$PWD/.aif-local/temporal.db"
```

In a second shell, supply an approved `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` through the host environment. Set `ANTHROPIC_BASE_URL` for an approved custom HTTPS endpoint. For the Coder token helper, set `AIF_CODER_GATEWAY=1`, the approved Coder Anthropic base URL, and `XDG_CACHE_HOME="$PWD/.aif-local/cache"`.

```bash
bazel run //python/examples/claude_aif_eval:namespace_run -- --local-dir "$PWD/.aif-local" --full
```

Use `--check-sources` to check the pins and staged verifier without connecting to Claude. Use `--preflight` to probe exact-model access before starting a Workflow. The default runs the smoke pair, one trial per arm. `--full` starts ten more trials per arm only after both smoke arms produce valid grades and expected skill evidence.

Each trial gets a fresh starter, Claude config, PID and network namespace, and a copy of the warmed package cache. A per-trial Unix socket carries model requests to the host relay. The runner confirms the agent Workflow closed and stops its transport before giving the retained workspace to the verifier in a fresh namespace. The namespace runtime uses the host resource limits. AIF's aggregate reporting and side-by-side judge are outside this comparison.

The bootstrap stages a copy of the verifier with one compatibility change. It replaces `pytest==9.0.3` with `pytest==8.3.5` in `tests/old_release/pyproject.toml` because the existing `pytest-asyncio==0.26.0` requires pytest below 9. The runner checks that the staged verifier matches the pinned source byte for byte with that one change. Both Temporal workers and the normal `reward.json` contract use the original verifier. Private checkouts, cached packages, workflow artifacts and per-check scores live under ignored `.aif-local/`.

## macOS with Docker Desktop

Use an Ubuntu 24.04 Linux driver container inside Docker Desktop to run the namespace recipe. Clone the pinned sources into `.aif-local` from macOS using your approved Git credentials before launching the driver. This keeps Git credentials outside the driver.

```bash
mkdir -p .aif-local
git clone --no-checkout https://github.com/temporalio/skill-evals.git .aif-local/skill-evals
git -C .aif-local/skill-evals checkout --detach b82a37a88766520e7f299b128e4877685d7fc504
git clone --no-checkout https://github.com/temporalio/claude-temporal-plugin.git .aif-local/claude-temporal-plugin
git -C .aif-local/claude-temporal-plugin checkout --detach 51bf87dafed0851eb2a679cd92773044841f14c7

docker run --rm -it --privileged -p 127.0.0.1:18233:18233 \
  --env ANTHROPIC_API_KEY --env ANTHROPIC_AUTH_TOKEN --env ANTHROPIC_BASE_URL \
  --mount "type=bind,src=$PWD,dst=/repo" --workdir /repo ubuntu:24.04 bash
```

In that Linux shell, install the driver prerequisites and start the same namespace runner. The Docker Desktop VM must permit nested namespace creation. The Docker Desktop path requires verification on a Mac.

```bash
apt-get update
apt-get install -y bubblewrap ca-certificates curl g++ git iproute2 python3.12 unzip util-linux zip
case "$(uname -m)" in
  x86_64) bazel_arch=x86_64 ;;
  aarch64) bazel_arch=arm64 ;;
  *) exit 1 ;;
esac
bazel_version=$(cat .bazelversion)
curl -fsSL "https://github.com/bazelbuild/bazel/releases/download/$bazel_version/bazel-$bazel_version-linux-$bazel_arch" \
  -o /usr/local/bin/bazel
chmod +x /usr/local/bin/bazel
curl -fsSL https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh
git config --global --add safe.directory /repo
git config --global --add safe.directory /repo/.aif-local/skill-evals
git config --global --add safe.directory /repo/.aif-local/claude-temporal-plugin
bash python/examples/claude_aif_eval/prepare_namespace.sh .aif-local
.aif-local/verifier-fallback/bin/temporal server start-dev --ip 127.0.0.1 \
  --port 17233 --ui-ip 0.0.0.0 --ui-port 18233 --db-filename "$PWD/.aif-local/temporal.db" &
bazel run //python/examples/claude_aif_eval:namespace_run -- --local-dir "$PWD/.aif-local" --full
```

## Original private-image runner

The original Linux Docker path uses the exact AIF Dockerfile and requires Artifact Registry access to its base image. This path runs the original staged verifier and is useful when reproducing the original packaging. The namespace quick start above includes the pytest compatibility change.

```bash
bazel run //python/examples/claude_aif_eval:run -- --local-dir "$PWD/.aif-local" --full
bazel test //python/tests/examples/claude_aif_eval/...
```
