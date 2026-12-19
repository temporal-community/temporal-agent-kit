from pathlib import Path

import pytest

from temporal_agent_kit.evals import dataset_folders
from temporal_agent_kit.evals.datasets import DatasetRef, DatasetTaskError


_COMMIT = "a" * 40


@pytest.fixture
def github_dataset(tmp_path, monkeypatch):
    monkeypatch.setattr(dataset_folders, "_download_archive", lambda *_: tmp_path.resolve())
    return dataset_folders.GitHubDatasetLoader(), DatasetRef(f"github://example/evals@{_COMMIT}")


async def test_reads_harbor_settings_and_grading_budget(tmp_path, github_dataset):
    task = tmp_path / "region" / "dispatch"
    task.mkdir(parents=True)
    (task / "instruction.md").write_text("Write a flight plan.")
    (task / "task.toml").write_text(
        'schema_version = "1.0"\n'
        '[environment]\ncpus = 2\ngpus = 1\ngpu_types = ["H100"]\nallow_internet = false\n'
        '[eval]\nsuite = "FlightPlanEvals"\n'
        '[eval.params]\nexpected_rows = 3\n'
        '[task]\nname = "org/dispatch"\n'
        '[verifier]\ntimeout_sec = 600.0\nenvironment_mode = "separate"\n'
    )
    tests = task / "tests"
    tests.mkdir()
    (tests / "instruction.md").write_text("Verifier fixture.")

    loader, ref = github_dataset
    manifest = await loader.read_dataset(ref)
    assert manifest.task_ids == ["dispatch"]
    settings = await loader.load_task(ref, "dispatch")
    assert settings.instruction == "Write a flight plan."
    assert settings.eval_suite == "FlightPlanEvals"
    assert settings.eval_params == {"expected_rows": 3}
    assert settings.name == "org/dispatch"
    assert settings.tables["verifier"] == {"timeout_sec": 600.0}
    environment = settings.tables["environment"]
    assert isinstance(environment, dict)
    assert environment["gpu_types"] == ["H100"]
    assert environment["allow_internet"] is False


async def test_collects_all_folder_errors_for_a_task(tmp_path, github_dataset):
    (tmp_path / "task.toml").write_text("[environment\n")
    environment = tmp_path / "environment"
    environment.mkdir()
    (environment / "symlink").symlink_to(tmp_path / "task.toml")

    loader, ref = github_dataset
    with pytest.raises(DatasetTaskError) as result:
        await loader.load_task(ref, tmp_path.name)

    assert len(result.value.problems) == 3
    assert "missing top-level instruction.md" in result.value.problems[0]
    assert "task.toml:" in result.value.problems[1]
    assert "environment/symlink must not be a symlink" in result.value.problems[2]


async def test_github_datasets_reuse_the_archive_for_a_pinned_commit(monkeypatch):
    downloads = []

    def download(owner: str, repo: str, commit: str, destination: Path) -> Path:
        downloads.append((owner, repo, commit))
        root = destination / "repository"
        for name in ("first", "second"):
            task = root / name
            task.mkdir(parents=True)
            (task / "instruction.md").write_text(name)
        return root.resolve()

    monkeypatch.setattr(dataset_folders, "_download_archive", download)
    loader = dataset_folders.GitHubDatasetLoader()
    uri = f"github://example/evals@{_COMMIT}"
    first = await loader.read_dataset(DatasetRef(f"{uri}/first"))
    second = await loader.load_task(DatasetRef(f"{uri}/second"), "second")

    assert (first.task_ids, first.version) == (["first"], _COMMIT)
    assert second.instruction == "second"
    assert downloads == [("example", "evals", _COMMIT)]
    with pytest.raises(ValueError, match="full commit SHA"):
        await loader.read_dataset(DatasetRef("github://example/evals@main/first"))


def test_task_order_and_ids_follow_the_manifest_or_relative_paths(tmp_path):
    tasks = []
    for name in ("z/last", "a/first"):
        task = tmp_path / name
        task.mkdir(parents=True)
        (task / "instruction.md").write_text("Write a report.")
        tasks.append(task)

    entries, errors = dataset_folders._task_paths(tmp_path, None)
    assert not errors
    assert entries == [("first", tasks[1]), ("last", tasks[0])]

    manifest = dataset_folders._DatasetSettings.model_validate(
        {"tasks": [{"name": "org/last"}, {"name": "org/missing"}, {"name": "org/first"}]}
    )
    entries, errors = dataset_folders._task_paths(tmp_path, manifest.tasks)
    assert not errors
    assert entries == [("last", tasks[0]), ("missing", tmp_path / "missing"), ("first", tasks[1])]


def test_digest_normalizes_declared_values_and_tracks_exact_files(tmp_path):
    environment = tmp_path / "environment"
    environment.mkdir()
    script = environment / "script"
    script.write_bytes(b"echo hello")
    first = dataset_folders._TaskSettings.model_validate(
        {"environment": {"build_timeout_sec": 600}, "metadata": {"ignored": True}}
    )
    second = dataset_folders._TaskSettings.model_validate(
        {"environment": {"build_timeout_sec": 600.0}}
    )
    before_tables = first.model_dump(mode="json", exclude_unset=True)
    later_tables = second.model_dump(mode="json", exclude_unset=True)
    files = dataset_folders._environment_files(environment)
    before = dataset_folders._task_digest("hello\n", before_tables, files)
    assert before == dataset_folders._task_digest("hello\n", later_tables, files)
    assert before != dataset_folders._task_digest("hello\r\n", later_tables, files)
    script.chmod(0o755)
    assert before != dataset_folders._task_digest(
        "hello\n", later_tables, dataset_folders._environment_files(environment)
    )
    (environment / "symlink").symlink_to(script)
    with pytest.raises(ValueError, match="must not be a symlink"):
        dataset_folders._environment_files(environment)
