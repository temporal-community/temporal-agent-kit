"""Create and reopen the benchmark workspace by its trial UUID."""

from __future__ import annotations

import asyncio
import os
from datetime import timedelta
from math import ceil

import modal
from modal.exception import AlreadyExistsError
from temporalio import activity
from temporalio.exceptions import ApplicationError

from temporal_agent_kit.agent_protocol import SandboxSetup
from temporal_agent_kit.evals import DatasetLoader, DatasetRef

DEFAULT_APP = "tak-terminal-bench"
DEFAULT_START_TIMEOUT = timedelta(minutes=20)


def _app_name() -> str:
    return os.getenv("TAK_TERMINAL_BENCH_MODAL_APP", DEFAULT_APP)


async def get_sandbox(sandbox_id: str) -> modal.Sandbox:
    return await modal.Sandbox.from_name.aio(_app_name(), sandbox_id)


async def run_command(
    sandbox: modal.Sandbox,
    *args: str,
    timeout: int,
    stdin: str | None = None,
    workdir: str | None = None,
) -> tuple[int, str, str]:
    process = await sandbox.exec.aio(*args, timeout=timeout, workdir=workdir)
    if stdin is not None:
        process.stdin.write(stdin)
        await process.stdin.drain.aio()
        process.stdin.write_eof()
        await process.stdin.drain.aio()
    status, stdout, stderr = await asyncio.gather(
        process.wait.aio(), process.stdout.read.aio(), process.stderr.read.aio()
    )
    return status, stdout, stderr


class SandboxActivities:
    def __init__(self, loader: DatasetLoader) -> None:
        self._loader = loader

    async def _image(self, setup: SandboxSetup) -> modal.Image:
        if setup.image is not None:
            return modal.Image.from_registry(setup.image)
        ref = setup.build_context
        if ref is None:
            raise ApplicationError(
                "The task has no sandbox image or build context", non_retryable=True
            )
        source = await self._loader.load_task(DatasetRef(ref.dataset_uri), ref.task_id)
        context = source.environment_dir
        if context is None or not (context / "Dockerfile").is_file():
            raise ApplicationError(
                "The task build context has no Dockerfile", non_retryable=True
            )
        return modal.Image.from_dockerfile(context / "Dockerfile", context_dir=context)

    @activity.defn
    async def create_trial_sandbox(self, sandbox_id: str, setup: SandboxSetup) -> None:
        if setup.compose or setup.gpus or setup.gpu_types or setup.healthcheck:
            raise ApplicationError(
                "This example supports single-container tasks without GPU or custom health checks",
                non_retryable=True,
            )
        if setup.network.network_mode == "allowlist":
            raise ApplicationError(
                "This example does not support task network allowlists",
                non_retryable=True,
            )
        image = await self._image(setup)
        app = await modal.App.lookup.aio(_app_name(), create_if_missing=True)
        try:
            sandbox = await modal.Sandbox.create.aio(
                app=app,
                name=sandbox_id,
                image=image,
                cpu=setup.cpus,
                memory=setup.memory_mb,
                env=setup.env,
                workdir=setup.workdir,
                timeout=ceil(setup.lifetime.total_seconds()),
                block_network=setup.network.allow_internet is False
                or setup.network.network_mode == "no-network",
            )
        except AlreadyExistsError:
            sandbox = await get_sandbox(sandbox_id)

        if setup.storage_mb is not None:
            # Modal does not expose a sandbox disk quota. Check that its disk meets the task's minimum.
            status, output, _ = await run_command(
                sandbox,
                "python",
                "-I",
                "-c",
                "import os; disk = os.statvfs('/'); print(disk.f_bavail * disk.f_frsize)",
                timeout=30,
            )
            if status or int(output) < setup.storage_mb * 1024 * 1024:
                await sandbox.terminate.aio()
                raise ApplicationError(
                    "Modal workspace has insufficient available disk",
                    non_retryable=True,
                )
