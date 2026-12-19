"""Read task settings and resolve local and GitHub dataset folders on the worker."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import tarfile
import tomllib
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Any
from unicodedata import normalize
from urllib.parse import unquote, urlsplit
from urllib.request import urlopen

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from temporal_agent_kit.agent_protocol.task_setup import NetworkPolicy
from temporal_agent_kit.evals.datasets import (
    DatasetHeader,
    DatasetRef,
    DatasetTaskError,
    Environment,
    TaskEntry,
    TaskSource,
    TimeoutSeconds,
)


class _TaskEval(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    suite: str | None = Field(default=None, min_length=1)
    params: dict[str, JsonValue] | None = None


class _TaskName(BaseModel):
    model_config = ConfigDict(strict=True)

    name: str | None = Field(default=None, min_length=1)


class _AgentSettings(NetworkPolicy):
    timeout_sec: TimeoutSeconds | None = None


class _VerifierSettings(BaseModel):
    model_config = ConfigDict(strict=True)

    timeout_sec: TimeoutSeconds | None = None


class _TaskSettings(BaseModel):
    model_config = ConfigDict(strict=True)

    task: _TaskName = Field(default_factory=_TaskName)
    environment: Environment | None = None
    agent: _AgentSettings = Field(default_factory=_AgentSettings)
    verifier: _VerifierSettings = Field(default_factory=_VerifierSettings)
    eval: _TaskEval = Field(default_factory=_TaskEval)


class _DatasetMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str | None = Field(default=None, min_length=1)
    version: str | None = Field(default=None, min_length=1)
    description: str | None = None
    keywords: list[str] | None = None
    authors: list[dict[str, str]] | None = None


class _DefaultEval(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    default_suite: str | None = Field(default=None, min_length=1)


class _HarborTaskEntry(BaseModel):
    model_config = ConfigDict(strict=True)

    name: str = Field(min_length=1)

    @property
    def task_id(self) -> str:
        return self.name.rsplit("/", 1)[-1]


class _DatasetSettings(BaseModel):
    model_config = ConfigDict(strict=True)

    dataset: _DatasetMetadata = Field(default_factory=_DatasetMetadata)
    eval: _DefaultEval = Field(default_factory=_DefaultEval)
    tasks: list[_HarborTaskEntry] | None = None


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as file:
            return tomllib.load(file)
    except FileNotFoundError:
        return {}


def _raise_walk_error(error: OSError) -> None:
    raise error


def _task_folders(root: Path) -> Iterator[Path]:
    for directory, subdirectories, files in os.walk(root, onerror=_raise_walk_error):
        subdirectories[:] = [name for name in subdirectories if name != ".git"]
        if "instruction.md" in files or "task.toml" in files:
            yield Path(directory)
            subdirectories[:] = [
                name for name in subdirectories
                if name not in {"environment", "solution", "steps", "tests"}
            ]


def _task_paths(
    root: Path, declared: list[_HarborTaskEntry] | None
) -> tuple[list[tuple[str, Path]], list[str]]:
    folders = sorted(
        _task_folders(root), key=lambda path: path.relative_to(root).as_posix().encode("utf-8")
    )
    by_name: dict[str, list[Path]] = {}
    for folder in folders:
        by_name.setdefault(folder.name, []).append(folder)
    errors = [
        f"{name}: more than one task folder has this name"
        for name, matches in by_name.items()
        if len(matches) > 1
    ]
    if declared is None:
        return [(folder.name, folder) for folder in folders], errors

    ordered = []
    seen: set[str] = set()
    for entry in declared:
        task_id = entry.task_id
        found = by_name.get(task_id, [])
        if task_id in seen:
            errors.append(f"{task_id}: listed more than once")
        elif not found:
            # Keep missing tasks in the manifest input so preflight can report
            # those alongside the validation errors from other tasks.
            ordered.append((task_id, root / task_id))
        elif len(found) == 1:
            ordered.append((task_id, found[0]))
        seen.add(task_id)
    return ordered, errors


def _contained_file(root: Path, path: Path) -> Path:
    if path.is_symlink():
        raise ValueError(f"{path.relative_to(root)} must not be a symlink")
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError(f"{path.relative_to(root)} leaves the dataset folder")
    return resolved


_GITHUB_PATH = re.compile(r"/([A-Za-z0-9_.-]+)@([0-9a-fA-F]{40})(?:/(.*))?")
_GITHUB_OWNER = re.compile(r"[A-Za-z0-9-]+")


def _github_ref(ref: DatasetRef) -> tuple[str, str, str, PurePosixPath]:
    uri = urlsplit(ref.uri)
    match = _GITHUB_PATH.fullmatch(uri.path)
    if (
        uri.scheme != "github"
        or not _GITHUB_OWNER.fullmatch(uri.netloc)
        or uri.query
        or uri.fragment
        or match is None
    ):
        raise ValueError("Expected github://owner/repo@<full commit SHA>/<path>")
    repo, commit, raw_path = match.groups()
    path = PurePosixPath(unquote(raw_path or ""))
    if repo in {".", ".."} or path.is_absolute() or ".." in path.parts:
        raise ValueError("GitHub dataset path must stay within the pinned repository")
    return uri.netloc, repo, commit.lower(), path


def _download_archive(owner: str, repo: str, commit: str, destination: Path) -> Path:
    url = f"https://codeload.github.com/{owner}/{repo}/tar.gz/{commit}"
    with TemporaryDirectory(dir=destination, prefix="archive-") as directory:
        temporary = Path(directory)
        archive = temporary / "source.tar.gz"
        with urlopen(url, timeout=30) as source, archive.open("wb") as file:
            shutil.copyfileobj(source, file)
        extracted = temporary / "tree"
        with tarfile.open(archive, "r:gz") as bundle:
            bundle.extractall(extracted, filter="data")
        [root] = extracted.iterdir()
        if not root.is_dir() or root.is_symlink():
            raise ValueError("GitHub archive must contain a repository directory")
        return root.rename(destination / "repository").resolve()


class FolderDatasetLoader:
    """Read Harbor task folders from an absolute file:// URL on the worker."""

    def _folder(self, ref: DatasetRef) -> tuple[Path, str | None]:
        uri = urlsplit(ref.uri)
        path = Path(unquote(uri.path))
        if (
            uri.scheme != "file" or uri.netloc or uri.query or uri.fragment
            or not path.is_absolute()
        ):
            raise ValueError("Expected file:///absolute/path to a dataset folder")
        return path.resolve(), None

    @staticmethod
    def task_schema() -> dict[str, Any]:
        """Return the JSON Schema for the task.toml tables the kit reads."""
        return _TaskSettings.model_json_schema()

    async def read_dataset(self, ref: DatasetRef) -> DatasetHeader:
        return await asyncio.to_thread(self._read_dataset, ref)

    async def load_task(self, ref: DatasetRef, task_id: str) -> TaskSource:
        return await asyncio.to_thread(self._load_task, ref, task_id)

    def _read_dataset(self, ref: DatasetRef) -> DatasetHeader:
        folder, revision = self._folder(ref)
        if not folder.is_dir():
            raise ValueError(f"Dataset folder does not exist: {ref.uri}")
        manifest_file = _contained_file(folder, folder / "dataset.toml")
        settings = _DatasetSettings.model_validate(_read_toml(manifest_file))
        tasks, errors = _task_paths(folder, settings.tasks)
        if errors:
            raise ValueError("\n".join(errors))
        if not tasks:
            raise ValueError(f"Dataset has no task folders: {ref.uri}")
        return DatasetHeader(
            name=settings.dataset.name or folder.name,
            version=revision or settings.dataset.version,
            default_eval_suite=settings.eval.default_suite,
            task_ids=[task_id for task_id, _ in tasks],
        )

    def _load_task(self, ref: DatasetRef, task_id: str) -> TaskSource:
        root, _ = self._folder(ref)
        if PurePosixPath(task_id).parts != (task_id,) or task_id == "..":
            raise DatasetTaskError(task_id, ["invalid task ID"])
        matches = [folder for folder in _task_folders(root) if folder.name == task_id]
        if len(matches) != 1:
            reason = "missing from the dataset" if not matches else "more than one task folder has this name"
            raise DatasetTaskError(task_id, [reason])
        folder = matches[0]
        errors = []
        instruction = ""
        environment = folder / "environment"
        try:
            instruction_file = _contained_file(root, folder / "instruction.md")
            if not instruction_file.is_file():
                raise ValueError("missing top-level instruction.md")
            instruction = instruction_file.read_bytes().decode("utf-8")
        except (OSError, ValueError) as exc:
            errors.append(f"instruction.md: {exc}")
        try:
            settings_file = _contained_file(root, folder / "task.toml")
            raw = _read_toml(settings_file)
            tables = {key: value for key, value in raw.items() if key in _TaskSettings.model_fields}
            for key, field in (("verifier", "timeout_sec"), ("task", "name")):
                table = tables.get(key)
                if isinstance(table, dict):
                    tables[key] = {field: table[field]} if field in table else {}
            eval_settings = tables.get("eval")
            task_settings = tables.get("task")
            source = TaskSource(
                id=task_id,
                instruction=instruction,
                name=task_settings.get("name") if isinstance(task_settings, dict) else None,
                eval_suite=eval_settings.get("suite") if isinstance(eval_settings, dict) else None,
                eval_params=eval_settings.get("params") if isinstance(eval_settings, dict) else None,
                tables=tables,
                environment_dir=environment if environment.is_dir() else None,
            )
        except (OSError, ValueError) as exc:
            errors.append(f"task.toml: {exc}")
        try:
            _, issues = _environment_paths(environment)
            errors.extend(issues)
        except (OSError, ValueError) as exc:
            errors.append(str(exc))
        if errors:
            raise DatasetTaskError(task_id, errors)
        return source


class GitHubDatasetLoader(FolderDatasetLoader):
    """Read Harbor tasks from a public GitHub repository at a full commit SHA."""

    def __init__(self) -> None:
        self._directory = TemporaryDirectory(prefix="tak-datasets-")
        self._archives: dict[tuple[str, str, str], Path] = {}
        self._lock = Lock()

    def _folder(self, ref: DatasetRef) -> tuple[Path, str]:
        owner, repo, commit, dataset_path = _github_ref(ref)
        key = (owner, repo, commit)
        with self._lock:
            if key not in self._archives:
                destination = Path(self._directory.name) / owner / repo / commit
                destination.mkdir(parents=True, exist_ok=True)
                self._archives[key] = _download_archive(owner, repo, commit, destination)
            root = self._archives[key]

        folder = (root / dataset_path).resolve()
        if not folder.is_relative_to(root):
            raise ValueError("GitHub dataset path leaves the pinned repository")
        return folder, commit


def _check_environment(environment: Path) -> None:
    if environment.is_symlink():
        raise ValueError("environment/ must not be a symlink")
    if environment.exists() and not environment.is_dir():
        raise ValueError("environment must be a directory")


_DIGEST_FORMAT = "tak-digest/1"


def _digest(payload: dict[str, JsonValue]) -> str:
    from rfc8785 import dumps

    return hashlib.sha256(dumps({"format": _DIGEST_FORMAT, **payload})).hexdigest()


def _environment_paths(folder: Path) -> tuple[dict[str, Path], list[str]]:
    _check_environment(folder)
    if not folder.exists():
        return {}, []
    paths: dict[str, Path] = {}
    errors = []
    for directory, directories, files in os.walk(folder, onerror=_raise_walk_error):
        parent = Path(directory)
        for name in directories.copy():
            path = parent / name
            if path.is_symlink():
                errors.append(f"environment/{path.relative_to(folder)} must not be a symlink")
                directories.remove(name)
        if ".git" in directories:
            directories.remove(".git")
        for name in files:
            file = parent / name
            relative = normalize("NFC", file.relative_to(folder).as_posix())
            if file.is_symlink():
                errors.append(f"environment/{relative} must not be a symlink")
            elif not file.is_file():
                errors.append(f"environment/{relative} must be a regular file")
            elif relative in paths:
                errors.append(f"duplicate NFC-normalized path environment/{relative}")
            else:
                paths[relative] = file
    return paths, errors


def _environment_files(folder: Path) -> list[dict[str, JsonValue]]:
    paths, errors = _environment_paths(folder)
    if errors:
        raise ValueError("; ".join(errors))
    entries: list[dict[str, JsonValue]] = []
    for relative in sorted(paths, key=lambda path: path.encode("utf-8")):
        file = paths[relative]
        with file.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        entries.append({
            "path": relative,
            "sha256": digest,
            "executable": bool(file.stat().st_mode & 0o111),
        })
    return entries


def _task_digest(
    instruction: str, tables: dict[str, JsonValue], environment: list[dict[str, JsonValue]]
) -> str:
    return _digest(
        {
            "instruction_sha256": hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
            "tables": tables,
            "environment": environment,
        }
    )


def _manifest_digest(entries: list[TaskEntry], default_eval_suite: str | None) -> str:
    return _digest(
        {
            "default_eval_suite": default_eval_suite,
            "tasks": [entry.model_dump(mode="json") for entry in entries],
        }
    )
