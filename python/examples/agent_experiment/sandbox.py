"""Docker workspace lifecycle for a single experiment turn."""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import suppress
from uuid import UUID

from pydantic_ai.workspaces import WorkspaceRef
from temporalio import activity
from temporalio.exceptions import ApplicationError

IMAGE = "python:3.13-slim"
_FIXTURE = b"item,amount\nnotebook,12\npen,5\nfolder,25\n"

_READ_OUTPUT = """
import errno
import json
import os
import stat

try:
    fd = os.open("/workspace/sales.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
except FileNotFoundError:
    result = {"status": "missing"}
except PermissionError:
    result = {"status": "invalid"}
except OSError as exc:
    if exc.errno != errno.ELOOP:
        raise
    result = {"status": "invalid"}
else:
    with os.fdopen(fd, "rb") as output:
        if not stat.S_ISREG(os.fstat(output.fileno()).st_mode):
            result = {"status": "invalid"}
        else:
            data = output.read(65537)
            if len(data) > 65536:
                result = {"status": "invalid"}
            else:
                try:
                    result = {"status": "saved", "output": data.decode()}
                except UnicodeDecodeError:
                    result = {"status": "invalid"}
print(json.dumps(result))
"""


# PID 1 removes the container via --rm when the retention period ends, even if
# the Temporal worker has exited. Bound the lifetime of an unfinished turn too.
_KEEP_WORKSPACE = """
import sys
import time
from pathlib import Path

finished = Path("/tmp/turn-finished")
until = time.monotonic() + 900
while not finished.is_dir():
    if time.monotonic() >= until:
        sys.exit()
    time.sleep(0.25)
time.sleep(max(0, finished.stat().st_mtime + int(sys.argv[1]) - time.time()))
"""


class WorkspaceUnavailable(Exception):
    """The selected turn's Docker container is gone or stopped."""


def _container_name(turn_id: str) -> str:
    return f"agent-kit-csv-{UUID(turn_id).hex}"


def workspace_ref(turn_id: str) -> WorkspaceRef:
    return WorkspaceRef(provider="docker", id=_container_name(turn_id))


async def _docker(
    *args: str, stdin: bytes | None = None, allow_missing: bool = False
) -> bytes:
    process = await asyncio.create_subprocess_exec(
        "docker",
        *args,
        stdin=asyncio.subprocess.PIPE if stdin is not None else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(30):
            stdout, stderr = await process.communicate(stdin)
    except (TimeoutError, asyncio.CancelledError):
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
        await process.wait()
        raise
    if process.returncode:
        message = stderr.decode(errors="replace").strip()
        if (
            "No such container" in message
            or "No such object" in message
            or "is not running" in message
        ):
            if allow_missing:
                return b""
            raise WorkspaceUnavailable(message)
        raise ApplicationError(
            message or f"Docker {args[0]} exited with status {process.returncode}.",
            type="CsvExperimentDockerError",
        )
    return stdout


async def _exec(container: str, *command: str, stdin: bytes | None = None) -> bytes:
    try:
        options = ("-i",) if stdin is not None else ()
        return await _docker("exec", *options, container, *command, stdin=stdin)
    except ApplicationError as exc:
        # Docker can interrupt an attached exec without stderr as the container expires.
        state = await _docker(
            "container",
            "inspect",
            "--format",
            "{{.State.Running}}",
            container,
            allow_missing=True,
        )
        if state.strip() != b"true":
            raise WorkspaceUnavailable(container) from exc
        raise


@activity.defn
async def prepare_csv_workspace(turn_id: str) -> None:
    container_name = _container_name(turn_id)
    retention_seconds = int(os.environ.get("CSV_EXPERIMENT_RETENTION_SECONDS", "7200"))
    if retention_seconds < 1:
        raise ApplicationError(
            "Sandbox retention must be positive.", non_retryable=True
        )
    await _docker("rm", "--force", container_name, allow_missing=True)
    created = await _docker(
        "run",
        "--pull=never",
        "--detach",
        "--rm",
        "--name",
        container_name,
        "--label=ai.pydantic.workspace=true",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=64",
        "--memory=256m",
        "--cpus=1",
        "--workdir=/workspace",
        "--user=1000:1000",
        "--tmpfs=/workspace:rw,nosuid,nodev,noexec,uid=1000,gid=1000,size=8m",
        "--tmpfs=/tmp:rw,nosuid,nodev,noexec,size=8m",
        "--tmpfs=/run/pydantic-ai:rw,nosuid,nodev,noexec,uid=1000,gid=1000,size=1m",
        IMAGE,
        "python",
        "-I",
        "-c",
        _KEEP_WORKSPACE,
        str(retention_seconds),
    )
    container_id = created.decode().strip()
    try:
        await _exec(
            container_id,
            "python",
            "-I",
            "-c",
            "import sys; from pathlib import Path; Path('sales.csv').write_bytes(sys.stdin.buffer.read())",
            stdin=_FIXTURE,
        )
    except (Exception, asyncio.CancelledError):
        await _docker("rm", "--force", container_id, allow_missing=True)
        raise


@activity.defn
async def retain_csv_workspace(turn_id: str) -> None:
    # mkdir preserves the original finish time if the Activity retries.
    await _exec(_container_name(turn_id), "mkdir", "-p", "/tmp/turn-finished")


async def read_csv_output(turn_id: str) -> dict[str, str]:
    output = await _exec(_container_name(turn_id), "python", "-I", "-c", _READ_OUTPUT)
    return json.loads(output)
