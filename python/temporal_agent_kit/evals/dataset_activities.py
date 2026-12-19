"""Validate dataset tasks against the experiment handler and worker-local eval suites."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import JsonValue
from temporalio import activity
from temporalio.exceptions import ApplicationError

from temporal_agent_kit.evals.dataset_folders import (
    _TaskSettings,
    _digest,
    _environment_files,
    _manifest_digest,
    _task_digest,
)
from temporal_agent_kit.evals.datasets import (
    _LOAD_MANIFEST,
    _LOAD_TASK,
    _PREBUILD_IMAGES,
    _DatasetTaskRequest,
    _LoadedDatasetTask,
    _PrebuildImagesRequest,
    _Task,
    DatasetInput,
    DatasetLoader,
    DatasetTaskError,
    ImageBuildContext,
    ImageBuilder,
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
    suite_name: str | None,
    default_suite: str | None,
    data: dict[str, JsonValue] | None,
) -> tuple[type[EvalSuite[Any]], EvalSuiteParams]:
    name = suite_name or default_suite
    if name is None:
        raise ValueError("No eval suite in task.toml or dataset.toml")
    suite = registered_suites.get(name)
    if suite is None:
        raise ValueError(f"Eval suite {name!r} is not registered on this worker")
    _, declaration = _suite_spec(suite)
    try:
        params = _decode_params(declaration.params, data)
        _resolve_suite_checks(declaration, params)
    except ValueError as exc:
        raise ValueError(f"Invalid params for eval suite {name!r}: {exc}") from exc
    return suite, params


def _compose_contexts(root: Path, compose: Path) -> dict[str, Path]:
    from yaml import YAMLError, safe_load

    try:
        configuration = safe_load(compose.read_bytes())
    except YAMLError as exc:
        raise ValueError(f"Invalid {compose.name}: {exc}") from exc
    services = configuration.get("services") if isinstance(configuration, dict) else None
    if not isinstance(services, dict) or not services:
        raise ValueError(f"{compose.name} must declare services")
    contexts: dict[str, Path] = {}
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
        contexts[name] = context
    return contexts


def _task_environment(
    source: TaskSource, settings: _TaskSettings
) -> tuple[list[dict[str, JsonValue]], ImageBuildContext | None, str | None]:
    root = source.environment
    if root is None:
        if settings.environment is not None and not settings.environment.docker_image:
            raise ValueError("[environment] needs environment/ or docker_image")
        return [], None, None
    if root.is_symlink() or not root.is_dir():
        raise ValueError("environment/ must be a directory and must not be a symlink")
    root = root.resolve()
    files = _environment_files(root)
    compose = root / "docker-compose.yaml"
    if compose.is_file():
        context = ImageBuildContext(root, compose, _compose_contexts(root, compose), settings.environment)
    elif settings.environment and settings.environment.docker_image:
        return files, None, None
    elif (root / "Dockerfile").is_file():
        context = ImageBuildContext(root=root, settings=settings.environment)
    else:
        raise ValueError("environment/ needs a Dockerfile, docker-compose.yaml or docker_image")
    return files, context, _digest({"environment": files})


def _source_identity(
    source: TaskSource,
) -> tuple[_TaskSettings, str, ImageBuildContext | None, str | None]:
    settings = _TaskSettings.model_validate(source.tables)
    raw_eval = settings.eval.model_dump(mode="json", exclude_unset=True)
    if (
        (settings.eval.suite is not None and settings.eval.suite != source.eval_suite)
        or (settings.eval.params is not None and settings.eval.params != source.eval_params)
    ):
        raise ValueError("task eval tables disagree with the loader's eval suite or params")
    if source.eval_suite is not None:
        raw_eval["suite"] = source.eval_suite
    if source.eval_params is not None:
        raw_eval["params"] = source.eval_params
    tables = settings.model_dump(mode="json", exclude_unset=True)
    if raw_eval:
        tables["eval"] = raw_eval
    files, context, image_digest = _task_environment(source, settings)
    digest = _task_digest(source.instruction, tables, files)
    return settings, digest, context, image_digest


class _DatasetActivities:
    def __init__(
        self,
        loader: DatasetLoader,
        suites: list[type[EvalSuite[Any]]],
        image_builder: ImageBuilder | None,
    ) -> None:
        self._loader = loader
        self._suites = {_suite_spec(suite)[0]: suite for suite in suites}
        self._image_builder = image_builder

    async def _checked_task(
        self,
        mapping: DatasetInput,
        validator: Draft202012Validator,
        task_id: str,
        default_suite: str | None,
        *,
        expected_digest: str | None = None,
    ) -> _Task[Any]:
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
            settings, digest, context, image_digest = await asyncio.to_thread(_source_identity, source)
            if expected_digest is not None and digest != expected_digest:
                problems.append(f"task digest changed (expected {expected_digest}, found {digest})")
        except (OSError, ValueError) as exc:
            problems.append(str(exc))
        try:
            payload = _validate_payload(mapping, validator, source.instruction)
        except ValueError as exc:
            problems.append(str(exc))
        try:
            suite, params = _validate_suite(self._suites, source.eval_suite, default_suite, source.eval_params)
        except ValueError as exc:
            problems.append(str(exc))
        if problems:
            raise DatasetTaskError(task_id, problems)
        return _Task(task_id, digest, payload, suite, params, settings.environment, context, image_digest)

    @activity.defn(name=_LOAD_MANIFEST)
    async def load_manifest(self, mapping: DatasetInput) -> Manifest:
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
            try:
                task = await self._checked_task(mapping, validator, task_id, listing.default_eval_suite)
                entries.append(TaskEntry(id=task.id, digest=task.digest))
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

    @activity.defn(name=_PREBUILD_IMAGES)
    async def prebuild_images(self, request: _PrebuildImagesRequest) -> dict[str, str]:
        images: dict[str, str] = {}
        builds: dict[str, tuple[ImageBuildContext, list[str]]] = {}
        errors = []
        for entry in request.manifest.tasks:
            try:
                source = await self._loader.load_task(request.ref, entry.id)
                if source.id != entry.id:
                    raise ValueError(f"loader returned task {source.id!r}")
                settings, digest, context, image_digest = await asyncio.to_thread(_source_identity, source)
                if digest != entry.digest:
                    raise ValueError("task digest changed since manifest validation")
                if context is not None and image_digest is not None:
                    builds.setdefault(image_digest, (context, []))[1].append(entry.id)
                elif settings.environment and settings.environment.docker_image:
                    images[entry.id] = settings.environment.docker_image
            except DatasetTaskError as exc:
                errors.extend(f"{entry.id}: {problem}" for problem in exc.problems)
            except (OSError, ValueError) as exc:
                errors.append(f"{entry.id}: {exc}")
        if errors:
            raise _invalid_dataset(errors)
        for digest, (context, task_ids) in builds.items():
            try:
                if self._image_builder is None:
                    raise ValueError("Configure AgentKitPlugin(image_builder=...) to build the task image")
                reference = await self._image_builder.lookup(digest)
                if reference is None:
                    reference = await self._image_builder.build(context, digest)
                if not reference:
                    raise ValueError("Image builder returned an empty reference")
                images.update(dict.fromkeys(task_ids, reference))
            except Exception as exc:
                errors.extend(f"{task_id}: image build failed: {exc}" for task_id in task_ids)
        if errors:
            raise _invalid_dataset(errors)
        return images

    @activity.defn(name=_LOAD_TASK)
    async def load_task(self, request: _DatasetTaskRequest) -> _LoadedDatasetTask:
        try:
            validator = _payload_validator(request.dataset)
            task = await self._checked_task(
                request.dataset,
                validator,
                request.entry.id,
                request.default_eval_suite,
                expected_digest=request.entry.digest,
            )
        except DatasetTaskError as exc:
            raise _invalid_dataset([f"{exc.task_id}: {problem}" for problem in exc.problems]) from exc
        except ValueError as exc:
            raise _invalid_dataset([f"{request.entry.id}: {exc}"]) from exc
        return _LoadedDatasetTask(
            payload=task.payload,
            eval_suite=_suite_spec(task.eval_suite)[0],
            eval_params=_encode_params(task.eval_params),
            environment=(
                task.environment.model_dump(mode="json", exclude_unset=True)
                if task.environment is not None
                else None
            ),
        )
