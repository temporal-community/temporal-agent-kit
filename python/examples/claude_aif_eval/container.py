"""Provision one Docker workspace per agent and collect evidence before removal."""

import asyncio
import hashlib
import json
import re
import shutil
import tarfile
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aiohttp import web
from examples.claude_aif_eval.model import ModelEndpoint
from examples.claude_aif_eval.workflow import (
    CLAUDE_MODEL,
    CONFIG_DIR,
    PLUGIN_DIR,
    GradeRequest,
    TrialSettings,
)
from examples.claude_csv_eval.container import docker
from temporal_agent_kit.ai_sdks.claude_agent_sdk import (
    AgentKitConnectionHooks,
    ConnectActivityInput,
    SubprocessConnector,
)
from temporal_agent_kit.evals import EvaluatorResult, PassFail
from temporalio import activity
from temporalio.client import WorkflowExecutionStatus

_TRIAL_LABEL = "agent-kit.claude-aif-eval"
_SKILL_DIRECTORY = re.compile(r"^Base directory for this skill: \S*/skills/([\w.-]+)\s*$")


async def _docker_archive(source: str, target: Path) -> None:
    """Copy bytes without extracting agent-controlled tar member paths on the host."""
    with target.open("wb") as output:
        process = await asyncio.create_subprocess_exec(
            "docker", "cp", source, "-", stdout=output, stderr=asyncio.subprocess.PIPE
        )
        try:
            async with asyncio.timeout(25):
                _, stderr = await process.communicate()
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
    if process.returncode:
        target.unlink(missing_ok=True)
        raise RuntimeError(f"Docker archive failed: {stderr.decode(errors='replace').strip()}")


def _recorded_skills(event: dict) -> set[tuple[str, str]]:
    """Claude records direct slash expansion as a synthetic user message."""
    result = set()
    message = event.get("message") or {}
    content = message.get("content", [])
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    for block in content:
        if not isinstance(block, dict):
            continue
        if event.get("type") == "user" and block.get("type") == "text":
            lines = block.get("text", "").splitlines()
            if lines and (match := _SKILL_DIRECTORY.fullmatch(lines[0])):
                result.add((match[1], "slash_expansion"))
        if (
            event.get("type") == "assistant"
            and block.get("type") == "tool_use"
            and block.get("name") == "Skill"
        ):
            skill = (block.get("input") or {}).get("skill")
            if isinstance(skill, str):
                result.add((skill.rsplit(":", 1)[-1], "skill_tool"))
    return result


def _transcript_skills(path: Path) -> set[tuple[str, str]]:
    result = set()
    with tarfile.open(path) as archive:
        for member in archive:
            if not member.isfile() or not member.name.endswith(".jsonl"):
                continue
            transcript = archive.extractfile(member)
            assert transcript is not None
            for line in transcript:
                try:
                    event = json.loads(line)
                except (UnicodeError, json.JSONDecodeError):
                    continue
                if isinstance(event, dict):
                    result.update(_recorded_skills(event))
    return result


def _verifier_result(path: Path, details: dict) -> EvaluatorResult:
    with tarfile.open(path) as archive:
        results = {}
        for member in archive:
            if member.name not in (
                "verifier/reward.json",
                "verifier/harness_error.json",
                "verifier/.exit",
            ):
                continue
            if not member.isfile() or member.size > 64_000 or member.name in results:
                raise ValueError(f"Invalid verifier artifact: {member.name}")
            artifact = archive.extractfile(member)
            assert artifact is not None
            results[member.name] = artifact.read()
    if marker := results.get("verifier/harness_error.json"):
        details["harness_error"] = json.loads(marker)
        details["outcome"] = "verifier_error"
        return EvaluatorResult(
            status="error",
            reasoning="AIF reported a verifier setup error.",
            details=details,
        )
    if "verifier/.exit" not in results:
        raise ValueError("AIF verifier did not leave an exit marker.")
    exit_code = int(results["verifier/.exit"])
    details["verifier_exit_code"] = exit_code
    if exit_code in (124, 137):
        raise ValueError("AIF verifier exceeded its time limit.")
    if "verifier/reward.json" not in results:
        raise ValueError("AIF verifier did not write reward.json.")
    rewards = json.loads(results["verifier/reward.json"])
    if (
        not isinstance(rewards, dict)
        or not rewards
        or any(type(value) not in (int, float) or value not in (0, 1) for value in rewards.values())
    ):
        raise ValueError("Expected a nonempty AIF map of binary per-check rewards.")
    verdict = PassFail.PASS if all(rewards.values()) else PassFail.FAIL
    details["rewards"] = rewards
    details["deterministic_verdict"] = verdict
    if details["agent_error"]:
        details["outcome"] = "agent_error"
        return EvaluatorResult(
            status="error",
            reasoning="The agent did not complete its turn.",
            details=details,
        )
    if not details["skill_check_passed"]:
        details["outcome"] = "skill_check_error"
        return EvaluatorResult(
            status="error",
            reasoning="Captured skill events do not match the arm.",
            details=details,
        )
    details["outcome"] = verdict
    return EvaluatorResult(status="completed", verdict=verdict, details=details)


@dataclass
class Trial:
    name: str
    run_id: str
    artifacts: Path
    skill_command: str | None
    network_created: bool = False
    container_created: bool = False
    relay: web.AppRunner | None = None
    relay_url: str | None = None
    setup_error: str | None = None


class TrialContainers:
    def __init__(
        self,
        *,
        image: str,
        endpoint: ModelEndpoint,
        task: Path,
        helpers: Path,
        plugin: Path,
        skill_command: str,
        artifact_root: Path,
        agent_seconds: int,
        verifier_seconds: int,
        cpus: int,
        memory_mb: int,
        allow_internet: bool,
    ) -> None:
        self.image = image
        self.endpoint = endpoint
        self.task = task
        self.helpers = helpers
        self.plugin = plugin
        self.skill_command = skill_command
        self.artifact_root = artifact_root
        self.agent_seconds = agent_seconds
        self.verifier_seconds = verifier_seconds
        self.cpus = cpus
        self.memory_mb = memory_mb
        self.allow_internet = allow_internet
        self.trials: dict[str, Trial] = {}

    @activity.defn
    async def prepare_trial(self, settings: TrialSettings) -> int:
        info = activity.info()
        assert info.workflow_id and info.workflow_run_id
        if settings.skill_command not in (None, self.skill_command):
            raise ValueError("Unsupported skill command.")
        name = "aif-" + hashlib.sha256(info.workflow_id.encode()).hexdigest()[:24]
        artifacts = self.artifact_root / name
        artifacts.mkdir(mode=0o700)
        trial = Trial(name, info.workflow_run_id, artifacts, settings.skill_command)
        self.trials[info.workflow_id] = trial
        (artifacts / "agent-execution.json").write_text(
            json.dumps(
                {
                    "workflow_id": info.workflow_id,
                    "run_id": info.workflow_run_id,
                    "skill_command": settings.skill_command,
                },
                indent=2,
            )
        )
        try:
            await self._provision(trial)
        except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
            trial.setup_error = str(exc)
            (artifacts / "sandbox-error.txt").write_text(trial.setup_error)
            raise
        return self.agent_seconds

    async def _provision(self, trial: Trial) -> None:
        name = trial.name
        await docker(
            "network",
            "create",
            "--label",
            _TRIAL_LABEL,
            *(("--internal",) if not self.allow_internet else ()),
            name,
        )
        trial.network_created = True
        await docker(
            "run",
            "--detach",
            "--name",
            name,
            "--label",
            _TRIAL_LABEL,
            "--network",
            name,
            "--cpus",
            str(self.cpus),
            "--memory",
            f"{self.memory_mb}m",
            "--security-opt",
            "no-new-privileges",
            "--entrypoint",
            "/bin/sleep",
            self.image,
            "infinity",
        )
        trial.container_created = True
        await docker(
            "exec",
            name,
            "bash",
            "-ec",
            'test ! -e /tests && test -z "$(ls -A /logs/verifier)" && mkdir -m 700 "$1"',
            "bash",
            CLAUDE_MODEL,
            CONFIG_DIR,
        )
        if trial.skill_command:
            await docker("exec", name, "mkdir", "-p", PLUGIN_DIR)
            await docker("cp", f"{self.plugin}/.", f"{name}:{PLUGIN_DIR}")
        await self._start_relay(trial)

    async def _start_relay(self, trial: Trial) -> None:
        addresses = await docker(
            "inspect",
            "--format",
            "{{range .NetworkSettings.Networks}}{{.Gateway}} {{.IPAddress}}{{end}}",
            trial.name,
        )
        bridge_ip, trial_ip = addresses.split()
        trial.relay, trial.relay_url = await self.endpoint.relay(bridge_ip, trial_ip)

    async def connect(self, request: ConnectActivityInput):
        info = activity.info()
        trial = self.trials.get(info.workflow_id or "")
        if trial is None or not trial.container_created or info.workflow_run_id != trial.run_id:
            raise RuntimeError("No sandbox was prepared for this Claude execution.")
        if ("--plugin-dir" in request.args) != bool(trial.skill_command):
            raise RuntimeError("Claude SDK plugin flags disagree with the prepared arm.")
        if not trial.relay_url:
            raise RuntimeError("No model relay was prepared for this trial.")
        env = {
            **request.env,
            "ANTHROPIC_BASE_URL": trial.relay_url,
            "ANTHROPIC_AUTH_TOKEN": "local-trial-relay",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": CLAUDE_MODEL,
            "ANTHROPIC_DEFAULT_SONNET_MODEL": CLAUDE_MODEL,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": CLAUDE_MODEL,
            "CLAUDE_CODE_SUBAGENT_MODEL": CLAUDE_MODEL,
        }
        env_args = [arg for key in env for arg in ("--env", key)]

        def record_stderr(line: str) -> None:
            with (trial.artifacts / "claude-stderr.log").open("a") as log:
                print(line, file=log)

        docker_cli = shutil.which("docker")
        if docker_cli is None:
            raise RuntimeError("Docker CLI is unavailable.")
        return await SubprocessConnector(stderr=record_stderr).connect(
            replace(
                request,
                cli_path=docker_cli,
                cwd=None,
                user=None,
                env=env,
                args=[
                    "exec",
                    "-i",
                    "--workdir",
                    "/workspace",
                    *env_args,
                    trial.name,
                    "claude",
                    *request.args,
                ],
            )
        )

    @activity.defn
    async def grade_trial(self, request: GradeRequest) -> EvaluatorResult:
        trial = self.trials[request.agent_id]
        details = {
            "artifacts": str(trial.artifacts),
            "agent_error": request.agent_error,
        }
        try:
            result = await self._grade_closed(request, trial, details)
        except (
            KeyError,
            OSError,
            RuntimeError,
            TimeoutError,
            ValueError,
            tarfile.TarError,
        ) as exc:
            details["outcome"] = "verifier_error"
            result = EvaluatorResult(status="error", reasoning=str(exc), details=details)
        (trial.artifacts / "grade-result.json").write_text(result.model_dump_json(indent=2))
        if "agent_close_time" in details:
            await self.remove(trial)
        return result

    async def _grade_closed(
        self, request: GradeRequest, trial: Trial, details: dict
    ) -> EvaluatorResult:
        handle = activity.client().get_workflow_handle(request.agent_id, run_id=trial.run_id)
        closed = await handle.describe(rpc_timeout=timedelta(seconds=10))
        if closed.status == WorkflowExecutionStatus.RUNNING or closed.close_time is None:
            raise RuntimeError("The agent execution has not closed.")
        details["agent_close_time"] = closed.close_time.isoformat()
        details["agent_status"] = closed.status.name if closed.status else "unknown"
        details["agent_run_id"] = trial.run_id

        if trial.relay is not None:
            await trial.relay.cleanup()
            trial.relay = None
        # Stop every process the agent left behind before adding the hidden tests.
        await docker("stop", "--time", "2", trial.name)
        workspace = trial.artifacts / "workspace.tar"
        await _docker_archive(f"{trial.name}:/workspace", workspace)
        details["workspace_archive"] = workspace.name
        evidence = set()
        transcript = trial.artifacts / "claude-projects.tar"
        try:
            await _docker_archive(f"{trial.name}:{CONFIG_DIR}/projects", transcript)
            details["claude_transcript_archive"] = transcript.name
            evidence.update(_transcript_skills(transcript))
        except RuntimeError as exc:
            details["transcript_error"] = str(exc)
        events = trial.artifacts / "skill-events.jsonl"
        init = None
        if events.is_file():
            details["sdk_skill_events"] = events.name
            for line in events.read_text().splitlines():
                event = json.loads(line)
                if event.get("subtype") == "init":
                    init = event
                evidence.update(map(tuple, event.get("invocations", [])))
        details["skill_invocations"] = [
            {"skill": name, "source": source} for name, source in sorted(evidence)
        ]
        discovered = init.get("skills") or [] if init else []
        if init:
            details["sdk_model"] = init.get("model")
        if trial.skill_command:
            target = trial.skill_command.split(":", 1)[1]
            details["skill_check_passed"] = (
                trial.skill_command in discovered and (target, "slash_expansion") in evidence
            )
        else:
            details["skill_check_passed"] = (
                init is not None
                and not any(name.startswith(("temporal:", "temporal-")) for name in discovered)
                and "transcript_error" not in details
                and not any(name.startswith("temporal-") for name, _ in evidence)
            )

        await docker("start", trial.name)
        await docker(
            "exec",
            trial.name,
            "bash",
            "-ec",
            'test ! -e /tests && test -z "$(ls -A /logs/verifier)" && mkdir /tests',
        )
        await docker("cp", f"{self.helpers}/.", f"{trial.name}:/tests")
        await docker("cp", f"{self.task}/task.toml", f"{trial.name}:/tests/task.toml")
        await docker("cp", f"{self.task}/tests/.", f"{trial.name}:/tests")
        details["verifier_started_at"] = datetime.now(UTC).isoformat()
        # Match Harbor's cwd, stdout/stderr capture, and exit marker.
        await docker(
            "exec",
            "--workdir",
            "/workspace",
            trial.name,
            "bash",
            "-c",
            'timeout --kill-after=5 "$1" bash /tests/test.sh > /logs/verifier/test-stdout.txt 2>&1; '
            'printf "%s\\n" "$?" > /logs/verifier/.exit',
            "bash",
            str(self.verifier_seconds),
            timeout=self.verifier_seconds + 10,
        )
        logs = trial.artifacts / "verifier.tar"
        await _docker_archive(f"{trial.name}:/logs/verifier", logs)
        details["verifier_archive"] = logs.name
        return _verifier_result(logs, details)

    async def remove(self, trial: Trial) -> None:
        if trial.relay is not None:
            await trial.relay.cleanup()
            trial.relay = None
        if trial.container_created:
            await docker("rm", "--force", trial.name)
            trial.container_created = False
        if trial.network_created:
            await docker("network", "rm", trial.name)
            trial.network_created = False

    def connection_hooks(self):
        trials = self.trials

        class CaptureSkillEvents(AgentKitConnectionHooks):
            async def on_message(self, message, query_context):
                trial = trials.get(activity.info().workflow_id or "")
                if trial:
                    if message.get("type") == "system" and message.get("subtype") == "init":
                        evidence = {
                            key: message.get(key)
                            for key in (
                                "type",
                                "subtype",
                                "skills",
                                "slash_commands",
                                "plugins",
                                "model",
                                "session_id",
                            )
                        }
                        self._append(trial, evidence)
                    elif invocations := _recorded_skills(message):
                        self._append(trial, {"invocations": sorted(invocations)})
                await super().on_message(message, query_context)

            @staticmethod
            def _append(trial: Trial, evidence: dict) -> None:
                with (trial.artifacts / "skill-events.jsonl").open("a") as log:
                    log.write(json.dumps(evidence) + "\n")

        return CaptureSkillEvents
