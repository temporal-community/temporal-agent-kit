#!/bin/bash
set -euo pipefail
scripts=$(cd "$(dirname "$0")" && pwd)
root=$1
shift
workspace=$1
state=$2
model_socket=$3
plugin_arm=$4
shift 4
ip link set lo up
plugin_mount=()
if [ "$plugin_arm" = "plugin" ]; then
  plugin_mount=(--ro-bind "$root/claude-temporal-plugin" /harbor/plugins/claude-temporal-plugin)
fi
exec "$root/bin/bwrap" --clearenv --unshare-pid --unshare-uts --new-session --die-with-parent \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
  --ro-bind "$root/verifier-fallback/hosts" /etc/hosts \
  --ro-bind "$root/verifier-fallback/nsswitch.conf" /etc/nsswitch.conf \
  --proc /proc --dev /dev --tmpfs /tmp --dir /home/trial \
  --ro-bind "$root/bin/uv" /tools/uv \
  --ro-bind "$root/verifier-fallback/bin/temporal" /tools/temporal \
  --ro-bind "$root/claude-bin/claude" /tools/claude \
  --ro-bind "$scripts/namespace_model_bridge.py" /tools/bridge.py \
  --bind "$workspace" /workspace --bind "$state/config" /tmp/aif-claude \
  --bind "$state/cache" /uv-cache --ro-bind "$model_socket" /model.sock \
  "${plugin_mount[@]}" --chdir /workspace \
  --setenv USER root --setenv HOME /home/trial --setenv PATH /tools:/usr/bin:/bin \
  --setenv UV_OFFLINE 1 --setenv UV_CACHE_DIR /uv-cache \
  --setenv ANTHROPIC_BASE_URL http://127.0.0.1:12000 --setenv ANTHROPIC_AUTH_TOKEN namespace-relay \
  --setenv CLAUDE_CONFIG_DIR /tmp/aif-claude --setenv CLAUDE_CODE_DISABLE_AUTO_MEMORY 1 \
  --setenv CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC 1 \
  --setenv ENABLE_BACKGROUND_TASKS 1 --setenv FORCE_AUTO_BACKGROUND_TASKS 1 \
  --setenv CLAUDE_CODE_ENTRYPOINT sdk-py --setenv IS_SANDBOX 1 \
  -- /bin/bash -ec '
    /usr/bin/python3 /tools/bridge.py </dev/null &
    bridge=$!
    for ((i = 0; i < 50; i++)); do
      if [ -f /tmp/model-relay-ready ]; then
        if [ "${1:-}" = --runtime-check ]; then
          test ! -e /tests
          test ! -e /logs/verifier
          test "$ANTHROPIC_AUTH_TOKEN" = namespace-relay
          test -z "${AIF_TEST_HOST_SENTINEL:-}"
          test -w /workspace
          command -v uv temporal python3 >/dev/null
          getent hosts localhost >/dev/null
          if [ "$2" = plugin ]; then
            test -f /harbor/plugins/claude-temporal-plugin/skills/temporal-developer/SKILL.md
          else
            test ! -e /harbor/plugins/claude-temporal-plugin
          fi
          /usr/bin/python3 -c "import urllib.request; assert urllib.request.urlopen(\"http://127.0.0.1:12000/health\", timeout=5).read() == b\"ok\""
          exec /tools/claude --version
        fi
        exec /tools/claude "$@"
      fi
      kill -0 "$bridge"
      sleep 0.1
    done
    exit 1
  ' bash "$@"
