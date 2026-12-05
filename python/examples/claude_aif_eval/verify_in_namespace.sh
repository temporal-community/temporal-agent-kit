#!/bin/bash
set -euo pipefail
umask 077
root=$1
shift
workspace=${1:-$root/verifier-fallback/workspace}
tests=${2:-$root/verifier-fallback/tests}
logs=${3:-$root/verifier-fallback/isolated-logs}
ip link set lo up
exec "$root/bin/bwrap" --clearenv --unshare-pid --unshare-uts --new-session --die-with-parent \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
  --ro-bind "$root/verifier-fallback/hosts" /etc/hosts --ro-bind "$root/verifier-fallback/nsswitch.conf" /etc/nsswitch.conf \
  --proc /proc --dev /dev --tmpfs /tmp --dir /home/trial \
  --ro-bind "$root/bin" /tools --ro-bind "$root/verifier-venv" /verifier-venv \
  --ro-bind "$root/verifier-fallback/bin" /verifier-tools \
  --bind "$root/verifier-fallback/uv-cache" /uv-cache \
  --bind "$workspace" /workspace \
  --ro-bind "$tests" /tests \
  --bind "$logs" /logs/verifier \
  --chdir /workspace --setenv USER root --setenv HOME /home/trial --setenv PATH /verifier-venv/bin:/verifier-tools:/usr/bin:/bin \
  --setenv UV_OFFLINE 1 --setenv UV_CACHE_DIR /uv-cache \
  -- /bin/bash -c 'timeout --kill-after=5 600 bash /tests/test.sh > /logs/verifier/test-stdout.txt 2>&1; printf "%s\n" "$?" > /logs/verifier/.exit'
