"""Validate dataset tasks against the experiment handler and worker-local eval suites."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import JsonValue
from temporalio import activity
from temporalio.exceptions import ApplicationError

from temporal_agent_kit.agent_protocol.task_setup import (
    AgentSetup,
    BuildContextRef,
    ComposeSetup,
    NetworkPolicy,
    SandboxSetup,
    TaskSetup,
)
from temporal_agent_kit.evals.dataset_folders import (
    _TaskSettings,
    _environment_files,
    _manifest_digest,
    _task_digest,
)
from temporal_agent_kit.evals.datasets import (
    _LOAD_MANIFEST,
    _LOAD_TASK,
    _DEFAULT_PHASE_TIMEOUT,
    _TRIAL_TIMEOUT_MARGIN,
    _DatasetTaskRequest,
    _LoadedDatasetTask,
    DatasetInput,
    DatasetLoader,
    DatasetRef,
    DatasetTaskError,
    Environment,
    Manifest,
    TaskEntry,
    TaskSource,
)
from temporal_agent_kit.evals.eval_workflow import EvalSuite, _resolve_suite_checks, _suite_spec
from temporal_agent_kit.evals.suite_params import EvalSuiteParams, _decode_params, _encode_params

if TYPE_CHECKING:
    from jsonschema import Draft202012Validator


def _invalid_dataset(errors: list[str]) -> ApplicationError:
    message = "\n".join(f"- {error}" for error in errors)
    return ApplicationError(
        f"Invalid experiment dataset:\n{message}",
        type="InvalidExperimentDataset",
        non_retryable=True,
    )


def _payload_validator(dataset: DatasetInput) -> Draft202012Validator:
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError
    from referencing import Registry

    try:
        Draft202012Validator.check_schema(dataset.payload_schema)
    except SchemaError as exc:
        raise ValueError(f"Invalid handler payload schema: {exc.message}") from exc
    return Draft202012Validator(
        dataset.payload_schema,
        registry=Registry(),
        format_checker=Draft202012Validator.FORMAT_CHECKER,
    )


def _validate_payload(
    dataset: DatasetInput, validator: Draft202012Validator, instruction: str
) -> dict[str, JsonValue]:
    from referencing.exceptions import Unresolvable

    payload = dataset.payload_defaults | {dataset.instruction_field: instruction}
    try:
        errors = sorted(validator.iter_errors(payload), key=lambda issue: (issue.json_path, issue.message))
    except Unresolvable as exc:
        raise ValueError(f"Unresolved handler schema reference: {exc}") from exc
    if errors:
        details = "; ".join(f"{error.json_path}: {error.message}" for error in errors)
        raise ValueError(f"Invalid handler payload: {details}")
    return payload


def _validate_suite(
    registered_suites: dict[str, type[EvalSuite[Any]]],
    source: TaskSource,
    task_suites: dict[str, str],
    default_suite: str | None,
) -> tuple[str, EvalSuiteParams]:
    name = source.eval_suite or task_suites.get(source.name or "") or default_suite
    if name is None:
        raise ValueError("No eval suite declared for this task")
    suite = registered_suites.get(name)
    if suite is None:
        raise ValueError(f"Eval suite {name!r} is not registered on this worker")
    _, declaration = _suite_spec(suite)
    try:
        params = _decode_params(declaration.params, source.eval_params)
        _resolve_suite_checks(declaration, params)
    except ValueError as exc:
        raise ValueError(f"Invalid params for eval suite {name!r}: {exc}") from exc
    return name, params


def _validate_compose(root: Path, compose: Path) -> None:
    from yaml import YAMLError, safe_load

    try:
        configuration = safe_load(compose.read_bytes())
    except YAMLError as exc:
        raise ValueError(f"Invalid {compose.name}: {exc}") from exc
    services = configuration.get("services") if isinstance(configuration, dict) else None
    if not isinstance(services, dict) or not services:
        raise ValueError(f"{compose.name} must declare services")
    for name, service in services.items():
        if not isinstance(name, str) or not isinstance(service, dict):
            raise ValueError(f"{compose.name} contains an invalid service")
        build = service.get("build")
        if build is None:
            continue
        location = build.get("context", ".") if isinstance(build, dict) else build
        if not isinstance(location, str) or Path(location).is_absolute() or "://" in location:
            raise ValueError(f"{compose.name} service {name!r} needs a local build context")
        context = (root / location).resolve()
        if not context.is_relative_to(root) or not context.is_dir():
            raise ValueError(f"{compose.name} service {name!r} must build within environment/")


def _task_setup(
    source: TaskSource, ref: DatasetRef
) -> tuple[str, TaskSetup, timedelta]:
    settings = _TaskSettings.model_validate(source.tables)
    tables = settings.model_dump(mode="json", exclude_unset=True)
    task = settings.task.model_dump(mode="json", exclude_unset=True)
    if source.name is not None:
        task["name"] = source.name
    if task:
        tables["task"] = task
    eval_settings = settings.eval.model_dump(mode="json", exclude_unset=True)
    if source.eval_suite is not None:
        eval_settings["suite"] = source.eval_suite
    if source.eval_params is not None:
        eval_settings["params"] = source.eval_params
    if eval_settings:
        tables["eval"] = eval_settings

    environment = settings.environment or Environment()
    files = []
    context = None
    compose = None
    if source.environment_dir is not None:
        root = source.environment_dir
        if root.is_symlink() or not root.is_dir():
            raise ValueError("environment/ must be a directory and must not be a symlink")
        root = root.resolve()
        files = _environment_files(root)
        compose_file = root / "docker-compose.yaml"
        if compose_file.is_file():
            _validate_compose(root, compose_file)
            compose = ComposeSetup(file=compose_file.name)
        if compose is not None or not environment.docker_image:
            if compose is None and not (root / "Dockerfile").is_file():
                raise ValueError("environment/ needs a Dockerfile, docker-compose.yaml or docker_image")
            context = BuildContextRef(dataset_uri=ref.uri, task_id=source.id)
    elif settings.environment is not None and not environment.docker_image:
        raise ValueError("[environment] needs environment/ or docker_image")

    setup_timeout = None
    if settings.environment is not None or source.environment_dir is not None:
        setup_timeout = (
            timedelta(seconds=environment.build_timeout_sec)
            if environment.build_timeout_sec is not None
            else _DEFAULT_PHASE_TIMEOUT
        )
    agent_timeout = (
        timedelta(seconds=settings.agent.timeout_sec)
        if settings.agent.timeout_sec is not None
        else _DEFAULT_PHASE_TIMEOUT
    )
    grading_timeout = (
        timedelta(seconds=settings.verifier.timeout_sec)
        if settings.verifier.timeout_sec is not None
        else _DEFAULT_PHASE_TIMEOUT
    )
    lifetime = (setup_timeout or timedelta()) + agent_timeout + grading_timeout + _TRIAL_TIMEOUT_MARGIN
    network_fields = set(NetworkPolicy.model_fields)
    agent_network = settings.agent.model_dump(include=network_fields, exclude_none=True)
    network = agent_network or environment.model_dump(include=network_fields, exclude_none=True)
    setup = TaskSetup(
        sandbox=SandboxSetup(
            image=environment.docker_image,
            build_context=context,
            compose=compose,
            cpus=environment.cpus,
            memory_mb=environment.memory_mb,
            storage_mb=environment.storage_mb,
            gpus=environment.gpus or 0,
            gpu_types=environment.gpu_types or [],
            env=environment.env or {},
            workdir=environment.workdir,
            healthcheck=environment.healthcheck,
            network=NetworkPolicy.model_validate(network),
            start_timeout=setup_timeout,
            lifetime=lifetime,
        ),
        agent=AgentSetup(
            mcp_servers=environment.mcp_servers or [],
            skills_dir=environment.skills_dir,
            timeout=agent_timeout,
        ),
    )
    return _task_digest(source.instruction, tables, files), setup, grading_timeout


class _DatasetActivities:
    def __init__(
        self,
        loader: DatasetLoader,
        suites: list[type[EvalSuite[Any]]],
    ) -> None:
        self._loader = loader
        self._suites: dict[str, type[EvalSuite[Any]]] = {}
        self._task_suites: dict[str, str] = {}
        for suite in suites:
            name, declaration = _suite_spec(suite)
            self._suites[name] = suite
            if declaration.task is not None:
                if declaration.task in self._task_suites:
                    raise ValueError(f"Multiple eval suites registered for Harbor task {declaration.task!r}")
                self._task_suites[declaration.task] = name

    async def _checked_task(
        self,
        mapping: DatasetInput,
        validator: Draft202012Validator,
        task_id: str,
        default_suite: str | None,
        *,
        expected_digest: str | None = None,
    ) -> tuple[str, _LoadedDatasetTask]:
        try:
            source = await self._loader.load_task(mapping.ref, task_id)
        except DatasetTaskError:
            raise
        except (OSError, ValueError) as exc:
            raise DatasetTaskError(task_id, [str(exc)]) from exc
        if source.id != task_id:
            raise DatasetTaskError(task_id, [f"loader returned task {source.id!r}"])
        problems: list[str] = []
        try:
            digest, setup, grading_timeout = await asyncio.to_thread(_task_setup, source, mapping.ref)
            if expected_digest is not None and digest != expected_digest:
                problems.append(f"task digest changed (expected {expected_digest}, found {digest})")
        except (OSError, OverflowError, ValueError) as exc:
            problems.append(str(exc))
        try:
            payload = _validate_payload(mapping, validator, source.instruction)
        except ValueError as exc:
            problems.append(str(exc))
        try:
            suite, params = _validate_suite(self._suites, source, self._task_suites, default_suite)
            eval_params = _encode_params(params)
        except ValueError as exc:
            problems.append(str(exc))
        if problems:
            raise DatasetTaskError(task_id, problems)
        return digest, _LoadedDatasetTask(
            payload=payload,
            eval_suite=suite,
            eval_params=eval_params,
            task_setup=setup,
            grading_timeout=grading_timeout,
        )

    @activity.defn(name=_LOAD_MANIFEST)
    async def load_manifest(self, mapping: DatasetInput) -> Manifest:
        activity.heartbeat()
        try:
            listing = await self._loader.read_dataset(mapping.ref)
            validator = _payload_validator(mapping)
        except (OSError, ValueError) as exc:
            raise _invalid_dataset([str(exc)]) from exc
        if not listing.task_ids or len(set(listing.task_ids)) != len(listing.task_ids):
            raise _invalid_dataset(["The dataset needs a nonempty list of unique task IDs"])
        entries = []
        errors = []
        for task_id in listing.task_ids:
            activity.heartbeat(task_id)
            try:
                digest, _ = await self._checked_task(mapping, validator, task_id, listing.default_eval_suite)
                entries.append(TaskEntry(id=task_id, digest=digest))
            except DatasetTaskError as exc:
                errors.extend(f"{task_id}: {problem}" for problem in exc.problems)
        if errors:
            raise _invalid_dataset(errors)
        digest = _manifest_digest(entries, listing.default_eval_suite)
        if mapping.ref.digest is not None and mapping.ref.digest != digest:
            raise _invalid_dataset([f"Manifest digest mismatch (expected {mapping.ref.digest}, found {digest})"])
        return Manifest(
            name=listing.name,
            version=listing.version,
            default_eval_suite=listing.default_eval_suite,
            tasks=entries,
            digest=digest,
        )

    @activity.defn(name=_LOAD_TASK)
    async def load_task(self, request: _DatasetTaskRequest) -> _LoadedDatasetTask:
        try:
            validator = _payload_validator(request.dataset)
            _, task = await self._checked_task(
                request.dataset,
                validator,
                request.entry.id,
                request.default_eval_suite,
                expected_digest=request.entry.digest,
            )
            return task
        except DatasetTaskError as exc:
            raise _invalid_dataset([f"{exc.task_id}: {problem}" for problem in exc.problems]) from exc
        except ValueError as exc:
            raise _invalid_dataset([f"{request.entry.id}: {exc}"]) from exc
