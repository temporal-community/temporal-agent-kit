"""Live Agent Kit comparison using Linux namespaces."""

import argparse
import asyncio
import json
import os
import shutil
import tarfile
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from examples.claude_aif_eval import container, run
from examples.claude_aif_eval.model import ModelEndpoint
from examples.claude_aif_eval.workflow import (
    ClaudeEfficacyAgent,
    ClaudeEfficacyEvals,
    GradeClosedTrial,
    GradeRequest,
)
from temporal_agent_kit.ai_sdks.claude_agent_sdk import (
    ClaudeAgentSDKPlugin,
    SubprocessConnector,
)
from temporal_agent_kit.evals import AgentExperiment
from temporal_agent_kit.plugin import AgentKitPlugin
from temporalio import activity
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.worker import Worker

SCRIPTS = Path(__file__).absolute().parent


def namespace_command() -> list[str]:
    profile = os.environ.get("AIF_NAMESPACE_APPARMOR_PROFILE")
    prefix = ["aa-exec", "-p", profile, "--"] if profile else []
    return [*prefix, "unshare", "-Urn"]


async def copy_stream(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()
    if writer.can_write_eof():
        writer.write_eof()


async def forward(reader, writer, port):
    try:
        incoming, outgoing = await asyncio.open_connection("127.0.0.1", port)
        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(copy_stream(reader, outgoing))
                tasks.create_task(copy_stream(incoming, writer))
        finally:
            outgoing.close()
    except (OSError, ExceptionGroup):
        pass
    finally:
        writer.close()


def make_archive(source, output, name):
    with tarfile.open(output, "w") as archive:
        archive.add(source, arcname=name)


class NamespaceTrials(container.TrialContainers):
    def __init__(self, source, endpoint, artifacts, local):
        super().__init__(
            image="linux-namespace",
            endpoint=endpoint,
            task=source.task,
            helpers=source.helpers,
            plugin=source.plugin,
            skill_command=source.skill_command,
            artifact_root=artifacts,
            agent_seconds=source.agent_seconds,
            verifier_seconds=source.verifier_seconds,
            cpus=source.cpus,
            memory_mb=source.memory_mb,
            allow_internet=False,
        )
        self.local = local
        self.fallback = local / "verifier-fallback"
        self.servers = {}
        self.transports = {}

    async def _provision(self, trial):
        root = trial.artifacts
        (root / "config").mkdir()
        await asyncio.to_thread(
            shutil.copytree, self.task / "environment/workspace", root / "workspace"
        )
        await asyncio.to_thread(shutil.copytree, self.fallback / "uv-cache", root / "cache")
        trial.relay, address = await self.endpoint.relay("127.0.0.1", "127.0.0.1")
        port = urlsplit(address).port
        # Open through a directory fd to fit Linux's Unix socket address limit.
        fd = os.open(root, os.O_DIRECTORY)
        try:
            self.servers[trial.name] = await asyncio.start_unix_server(
                lambda reader, writer: forward(reader, writer, port),
                path=f"/proc/self/fd/{fd}/model.sock",
            )
        finally:
            os.close(fd)
        trial.container_created = True

    async def connect(self, request):
        info = activity.info()
        trial = self.trials[info.workflow_id]
        if info.workflow_run_id != trial.run_id:
            raise RuntimeError("Sandbox belongs to another agent execution.")
        if ("--plugin-dir" in request.args) != bool(trial.skill_command):
            raise RuntimeError("SDK plugin flags disagree with the arm.")

        def stderr(line):
            with (trial.artifacts / "claude-stderr.log").open("a") as output:
                print(line, file=output)

        command = namespace_command()
        launcher = shutil.which(command[0])
        if launcher is None:
            raise RuntimeError(f"Missing namespace launcher: {command[0]}")
        transport = await SubprocessConnector(stderr=stderr).connect(
            replace(
                request,
                cli_path=launcher,
                cwd=None,
                env={},
                user=None,
                args=[
                    *command[1:],
                    "bash",
                    str(SCRIPTS / "solve_in_namespace.sh"),
                    str(self.local),
                    str(trial.artifacts / "workspace"),
                    str(trial.artifacts),
                    str(trial.artifacts / "model.sock"),
                    "plugin" if trial.skill_command else "baseline",
                    *request.args,
                ],
            )
        )
        self.transports[trial.name] = transport
        return transport

    async def _grade_closed(self, request, trial, details):
        handle = activity.client().get_workflow_handle(request.agent_id, run_id=trial.run_id)
        closed = await handle.describe(rpc_timeout=timedelta(seconds=10))
        if closed.status == WorkflowExecutionStatus.RUNNING or closed.close_time is None:
            raise RuntimeError("The agent execution has not closed.")
        details.update(
            agent_close_time=closed.close_time.isoformat(),
            agent_status=closed.status.name,
            agent_run_id=trial.run_id,
        )
        await self.remove(trial)
        root = trial.artifacts
        await asyncio.to_thread(
            make_archive, root / "workspace", root / "workspace.tar", "workspace"
        )
        details["workspace_archive"] = "workspace.tar"
        evidence = set()
        projects = root / "config/projects"
        if projects.is_dir():
            archive = root / "claude-projects.tar"
            await asyncio.to_thread(make_archive, projects, archive, "projects")
            evidence.update(container._transcript_skills(archive))
            details["claude_transcript_archive"] = archive.name

        init = {}
        events = root / "skill-events.jsonl"
        if events.is_file():
            details["sdk_skill_events"] = events.name
            for line in events.read_text().splitlines():
                event = json.loads(line)
                if event.get("subtype") == "init":
                    init = event
                evidence.update(map(tuple, event.get("invocations", [])))
        details["skill_invocations"] = [
            {"skill": name, "source": origin} for name, origin in sorted(evidence)
        ]
        discovered = init.get("skills") or []
        details["sdk_model"] = init.get("model")
        if trial.skill_command:
            target = trial.skill_command.split(":", 1)[1]
            details["skill_check_passed"] = (
                trial.skill_command in discovered and (target, "slash_expansion") in evidence
            )
        else:
            details["skill_check_passed"] = bool(
                init
                and projects.is_dir()
                and not any(s.startswith(("temporal:", "temporal-")) for s in discovered)
                and not any(s.startswith("temporal-") for s, _ in evidence)
            )

        logs = root / "verifier"
        logs.mkdir()
        details["verifier_started_at"] = datetime.now(UTC).isoformat()
        verifier = await asyncio.create_subprocess_exec(
            *namespace_command(),
            "bash",
            str(SCRIPTS / "verify_in_namespace.sh"),
            str(self.local),
            str(root / "workspace"),
            str(self.fallback / "tests"),
            str(logs),
        )
        try:
            async with asyncio.timeout(self.verifier_seconds + 10):
                if await verifier.wait():
                    raise RuntimeError("Verifier namespace setup failed.")
        finally:
            if verifier.returncode is None:
                verifier.kill()
                await verifier.wait()
        archive = root / "verifier.tar"
        await asyncio.to_thread(make_archive, logs, archive, "verifier")
        details["verifier_archive"] = archive.name
        return container._verifier_result(archive, details)

    async def remove(self, trial):
        transport = self.transports.pop(trial.name, None)
        if transport is not None:
            async with asyncio.timeout(15):
                await transport.close()
        server = self.servers.pop(trial.name, None)
        if server:
            server.close()
            await server.wait_closed()
            (trial.artifacts / "model.sock").unlink(missing_ok=True)
        if trial.relay is not None:
            await trial.relay.cleanup()
            trial.relay = None
        trial.container_created = False


async def pair(client, source, endpoint, repetitions, evidence, local):
    evidence.mkdir(mode=0o700)
    manager = NamespaceTrials(source, endpoint, evidence, local)
    queue = f"aif-namespace-{uuid4().hex}"
    try:
        async with Worker(
            client,
            task_queue=queue,
            workflows=[AgentExperiment, ClaudeEfficacyAgent, ClaudeEfficacyEvals, GradeClosedTrial],
            activities=[manager.prepare_trial, manager.grade_trial],
            plugins=[
                ClaudeAgentSDKPlugin(connector=manager, connection_hooks=manager.connection_hooks())
            ],
        ):
            handle = await client.start_workflow(
                AgentExperiment.run,
                source.matrix(queue, repetitions, 2),
                id=queue,
                task_queue=queue,
            )
            print(f"Experiment {handle.id}, run {handle.first_execution_run_id}", flush=True)
            result = await handle.result()
            (evidence / "experiment.json").write_text(result.model_dump_json(indent=2))
            successful = 0
            for trial in result.trials:
                if not trial.agent_execution:
                    print(
                        f"{trial.variant_id} #{trial.repetition}: {trial.agent_error}", flush=True
                    )
                    continue
                execution = trial.agent_execution
                sandbox = manager.trials.get(execution.workflow_id)
                if sandbox and sandbox.container_created:
                    await client.execute_workflow(
                        GradeClosedTrial.run,
                        args=[
                            GradeRequest(
                                agent_id=execution.workflow_id, agent_error=trial.agent_error
                            ),
                            source.verifier_seconds,
                        ],
                        id=f"{execution.workflow_id}/evidence",
                        task_queue=queue,
                    )
                grade_file = sandbox.artifacts / "grade-result.json" if sandbox else None
                grade = (
                    json.loads(grade_file.read_text())
                    if grade_file and grade_file.is_file()
                    else {}
                )
                outcome = (grade.get("details") or {}).get("outcome", "error")
                successful += outcome in ("pass", "fail")
                print(
                    f"{trial.variant_id} #{trial.repetition}: {outcome} {execution.workflow_id} / {execution.run_id}",
                    flush=True,
                )
            return successful == 2 * repetitions
    finally:
        await asyncio.gather(*(manager.remove(item) for item in manager.trials.values()))


def validate_staged_verifier(source, local):
    staged = local / "verifier-fallback/tests"
    files = {
        file.relative_to(source.helpers): file
        for file in source.helpers.rglob("*")
        if file.is_file()
    }
    tests = source.task / "tests"
    files.update({file.relative_to(tests): file for file in tests.rglob("*") if file.is_file()})
    files[Path("task.toml")] = source.task / "task.toml"
    for relative, original in files.items():
        expected = original.read_bytes()
        if relative == Path("old_release/pyproject.toml"):
            assert expected.count(b"pytest==9.0.3") == 1
            expected = expected.replace(b"pytest==9.0.3", b"pytest==8.3.5", 1)
        if (staged / relative).read_bytes() != expected:
            raise ValueError(f"Unexpected staged changes in {relative}.")
    actual = {file.relative_to(staged) for file in staged.rglob("*") if file.is_file()}
    if actual != set(files):
        raise ValueError("Unexpected staged verifier files.")


async def main(args):
    local = args.local_dir.resolve()
    source = run.Source.load(local)
    validate_staged_verifier(source, local)
    if args.check_sources:
        print("Pinned sources and staged verifier validated.")
        return 0
    endpoint = ModelEndpoint.load()
    await endpoint.probe()
    print(f"Authorized {run.MODEL} at effort {run.EFFORT}.", flush=True)
    if args.preflight:
        return 0
    client = await Client.connect(
        args.temporal_address, plugins=[AgentKitPlugin(evaluators=ClaudeEfficacyEvals.evaluators)]
    )
    output = local / "namespace-runs" / uuid4().hex
    output.mkdir(parents=True, mode=0o700)
    (output / "provenance.json").write_text(
        json.dumps(
            {
                "experiment": run.EXPERIMENT,
                "aif_sha": run.AIF_SHA,
                "plugin_sha": run.PLUGIN_SHA,
                "task": run.TASK,
                "model": run.MODEL,
                "effort": run.EFFORT,
                "runtime": "Linux namespaces with warmed offline task dependencies",
                "verifier_override": "old_release/pyproject.toml pytest==8.3.5",
            },
            indent=2,
        )
    )
    ok = await pair(client, source, endpoint, 1, output / "smoke", local)
    if ok and args.full:
        ok = await pair(client, source, endpoint, run.FULL_REPETITIONS, output / "full", local)
    return 0 if ok else 1


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-dir", type=Path, required=True)
    parser.add_argument("--temporal-address", default="127.0.0.1:17233")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--check-sources", action="store_true")
    mode.add_argument("--full", action="store_true")
    try:
        raise SystemExit(asyncio.run(main(parser.parse_args())))
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None
