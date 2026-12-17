"""Run Docker commands for benchmark workspaces and verifiers."""

import asyncio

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
