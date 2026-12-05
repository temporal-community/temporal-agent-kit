#!/usr/bin/env bash
# Reconstruct the gitignored Linux harness through the caller's Git credentials.
set -euo pipefail
umask 077
local_dir=${1:-.aif-local}
mkdir -p "$local_dir"
local_dir=$(realpath "$local_dir")
fallback="$local_dir/verifier-fallback"

checkout() {
  local url=$1 sha=$2 directory=$3
  if [ ! -d "$directory/.git" ]; then
    git clone --no-checkout "$url" "$directory"
    git -C "$directory" checkout --detach "$sha"
  fi
  test "$(git -C "$directory" rev-parse HEAD)" = "$sha"
  test -z "$(git -C "$directory" status --porcelain --untracked-files=all --ignored)"
}
checkout https://github.com/temporalio/skill-evals.git b82a37a88766520e7f299b128e4877685d7fc504 "$local_dir/skill-evals"
checkout https://github.com/temporalio/claude-temporal-plugin.git 51bf87dafed0851eb2a679cd92773044841f14c7 "$local_dir/claude-temporal-plugin"
task="$local_dir/skill-evals/datasets/temporal-developer-efficacy/fieldcase-parts-release"
helpers="$local_dir/skill-evals/temporal_evals/verifier"

case $(uname -m) in
  x86_64) temporal_arch=amd64; claude_arch=x64 ;;
  aarch64) temporal_arch=arm64; claude_arch=arm64 ;;
  *) echo "Use Linux x86_64 or arm64." >&2; exit 1 ;;
esac
test "$(uname -s)" = Linux
for program in uv bwrap unshare ip python3.12 curl; do
  command -v "$program" >/dev/null || { echo "Missing prerequisite: $program" >&2; exit 1; }
done
mkdir -p "$fallback/bin" "$local_dir/bin" "$local_dir/claude-bin"
for binary in uv bwrap; do
  source_path=$(command -v "$binary")
  target="$local_dir/bin/$binary"
  if [ ! "$source_path" -ef "$target" ]; then
    install -m 700 "$source_path" "$target"
  fi
done

if [ ! -x "$fallback/bin/temporal" ]; then
  curl --fail --silent --show-error --location \
    "https://github.com/temporalio/cli/releases/download/v1.8.1/temporal_cli_1.8.1_linux_$temporal_arch.tar.gz" |
    tar -xz -C "$fallback/bin" temporal
fi
if [ ! -x "$local_dir/claude-bin/claude" ]; then
  curl --fail --silent --show-error --location \
    "https://registry.npmjs.org/@anthropic-ai/claude-code-linux-$claude_arch/-/claude-code-linux-$claude_arch-2.1.293.tgz" |
    tar -xz --strip-components=1 -C "$local_dir/claude-bin" package/claude
fi
ln -sfn /tools/uv "$fallback/bin/uv"
printf '127.0.0.1 localhost\n::1 localhost\n' > "$fallback/hosts"
printf 'hosts: files\n' > "$fallback/nsswitch.conf"

scratch=$(mktemp -d "$fallback/prepare.XXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
mkdir "$scratch/tests" "$scratch/starter" "$scratch/old-release"
cp -a "$helpers/." "$task/tests/." "$task/task.toml" "$scratch/tests/"
python3.12 - "$scratch/tests/old_release/pyproject.toml" <<'PY'
import sys
from pathlib import Path

fixture = Path(sys.argv[1])
content = fixture.read_bytes()
if content.count(b"pytest==9.0.3") != 1:
    raise SystemExit("The pinned verifier fixture no longer matches the expected pytest override.")
fixture.write_bytes(content.replace(b"pytest==9.0.3", b"pytest==8.3.5", 1))
PY
cp -a "$task/environment/workspace/." "$scratch/starter/"
cp -a "$scratch/tests/old_release/." "$scratch/old-release/"
export UV_CACHE_DIR="$fallback/uv-cache"
uv sync --project "$scratch/starter" --python "$(command -v python3.12)"
uv sync --project "$scratch/old-release" --python "$(command -v python3.12)"
if [ ! -x "$local_dir/verifier-venv/bin/python" ]; then
  uv venv --python "$(command -v python3.12)" "$local_dir/verifier-venv"
fi
uv pip install --python "$local_dir/verifier-venv/bin/python" temporalio==1.30.0

if [ -d "$fallback/tests" ]; then
  diff -qr "$scratch/tests" "$fallback/tests"
else
  mv "$scratch/tests" "$fallback/tests"
fi
echo "Namespace harness prepared under $local_dir"
