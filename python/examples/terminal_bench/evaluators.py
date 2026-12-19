"""Grade the Cargo Flight Dispatch submission in the agent's Modal workspace."""

import json
from datetime import timedelta
from pathlib import Path

from modal.exception import NotFoundError
from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from examples.terminal_bench import modal_sandbox
    from temporal_agent_kit import agent
    from temporal_agent_kit.evals import (
        Check,
        Equals,
        EvalSuite,
        EvaluatorInput,
        EvaluatorResult,
    )


_GRADE = r"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

def grade():
    payload = json.load(sys.stdin)
    data = Path("/app/data")
    if data.is_symlink() or (data.exists() and not data.is_dir()):
        data.unlink()
    elif data.exists():
        shutil.rmtree(data)
    data.mkdir()
    for name, content in payload["data"].items():
        (data / name).write_text(content)
    output = Path("/output")
    if output.is_symlink() or (output.exists() and not output.is_dir()):
        output.unlink()
    output.mkdir(exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="tak-cargo-grade-") as directory:
        root = Path(directory)
        checks = root / "test_cargo.py"
        checks.write_text(payload["checks"])
        grader = root / "grader"
        subprocess.run([sys.executable, "-I", "-m", "venv", str(grader)], check=True)
        grader_python = str(grader / "bin/python")
        subprocess.run([grader_python, "-I", "-m", "pip", "install", "-q", "pytest==9.1.1"], check=True)

        try:
            apt_list = Path("/app/apt-packages.txt")
            if apt_list.is_file():
                packages = [line.strip() for line in apt_list.read_text().splitlines()
                            if line.strip() and not line.lstrip().startswith("#")]
                if not all(re.fullmatch(r"[a-z0-9][a-z0-9+.-]*(:[a-z0-9]+)?(=[a-z0-9:~+.-]*)?", package)
                           for package in packages):
                    raise ValueError("invalid apt package list")
                if packages:
                    subprocess.run(["apt-get", "update"], check=True)
                    subprocess.run(["apt-get", "install", "-y", "--no-install-recommends", *packages], check=True)
            python = sys.executable
            requirements = Path("/app/requirements.txt")
            if requirements.is_file() and requirements.stat().st_size:
                submission = root / "submission"
                subprocess.run([sys.executable, "-I", "-m", "venv", str(submission)], check=True)
                python = str(submission / "bin/python")
                subprocess.run([python, "-I", "-m", "pip", "install", "-q", "-r", str(requirements)], check=True)
        except (ValueError, subprocess.CalledProcessError) as error:
            print(f"Submission dependency setup failed: {error}", file=sys.stderr)
            sys.exit(1)

        run = subprocess.run(
            [grader_python, "-I", "-m", "pytest", "-q", str(checks)],
            cwd=root,
            env={**os.environ, "TAK_SUBMISSION_PYTHON": python, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        )
        return run.returncode

try:
    sys.exit(grade())
except (OSError, ValueError, subprocess.SubprocessError) as error:
    print(f"Could not run the grader: {error}", file=sys.stderr)
    sys.exit(2)
"""


@agent.activity_evaluator_defn(
    activity_config={
        "start_to_close_timeout": timedelta(minutes=10),
        "retry_policy": RetryPolicy(maximum_attempts=1),
    }
)
async def grade_cargo_flight_dispatch(
    evaluation: EvaluatorInput,
) -> EvaluatorResult[float]:
    sandbox_id = evaluation.trial_uuid
    try:
        sandbox = await modal_sandbox.get_sandbox(sandbox_id)
    except NotFoundError:
        return EvaluatorResult(
            status="error", reasoning=f"Trial sandbox {sandbox_id} is unavailable"
        )
    try:
        fixture = Path(__file__).with_name("cargo_flight_dispatch")
        payload = json.dumps(
            {
                "checks": (fixture / "checks.py").read_text(),
                "data": {
                    path.name: path.read_text()
                    for path in sorted(fixture.glob("*.json"))
                },
            }
        )
        status, stdout, stderr = await modal_sandbox.run_command(
            sandbox, "python", "-I", "-c", _GRADE, timeout=580, stdin=payload
        )
        if status in (0, 1):
            return EvaluatorResult(
                status="completed",
                value=float(status == 0),
                reasoning=stdout[-3000:] or stderr[-3000:],
            )
        return EvaluatorResult(
            status="error",
            reasoning=stderr[-3000:] or f"Grader exited with status {status}",
        )
    finally:
        await sandbox.terminate.aio()


@agent.eval_suite_defn(task="terminal-bench/cargo-flight-dispatch")
class CargoFlightDispatchEvals(EvalSuite):
    checks = (Check(grade_cargo_flight_dispatch, criterion=Equals(1)),)
