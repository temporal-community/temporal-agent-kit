"""Run commands in the Docker workspace assigned to this trial."""

import asyncio
from datetime import timedelta

from temporal_agent_kit import agent
from temporal_agent_kit.agent_workflow import Injected
from temporalio.common import RetryPolicy

# Starting a container on a cold host can include pulling a benchmark image.
CONTAINER_START_TIMEOUT_SECONDS = 900


async def docker(
    *args: str, timeout: float = 60, check: bool = True
) -> tuple[int, str, str]:
    process = await asyncio.create_subprocess_exec(
        "docker",
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError) as error:
        if process.returncode is None:
            process.kill()
        await process.wait()
        if isinstance(error, TimeoutError):
            raise TimeoutError(
                f"Docker {args[0]} timed out after {timeout:g}s."
            ) from None
        raise
    out, err = stdout.decode(errors="replace"), stderr.decode(errors="replace")
    status = process.returncode
    assert status is not None
    if check and status:
        raise RuntimeError(
            f"Docker {args[0]} failed ({status}): {(err or out)[-3000:]}"
        )
    return status, out, err


@agent.activity_tool_defn(
    activity_config={
        "start_to_close_timeout": timedelta(seconds=140),
        "retry_policy": RetryPolicy(maximum_attempts=1),
    },
)
async def docker_exec(command: str, container: Injected[str]) -> dict[str, int | str]:
    """Run a shell command in this task's Docker workspace."""
    status, out, err = await docker(
        "exec",
        container,
        "timeout",
        "-k",
        "5s",
        "120s",
        "sh",
        "-c",
        command,
        timeout=135,
        check=False,
    )
    return {"exit_code": status, "stdout": out[-12_000:], "stderr": err[-4_000:]}
