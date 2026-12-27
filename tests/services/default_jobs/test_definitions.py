"""Tests for default-job configuration and its place in the job graph."""

from dataclasses import replace

import pytest

from app.services.database.models.app import Job, JobTask
from app.services.default_jobs.definitions import (
    DEFAULT_JOBS,
    DefaultJobValidationError,
    parse_config,
)
from app.services.default_jobs.job_factory import config_for, template_for
from app.services.jobs.executors import ExecutorRegistry
from app.services.jobs.graph_service import JobGraphService, JobGraphValidationError
from app.services.jobs.models import JobTaskInput


@pytest.mark.parametrize("key", DEFAULT_JOBS)
def test_every_template_has_valid_defaults_that_round_trip(key) -> None:
    config = parse_config(key, None)
    assert parse_config(key, config.model_dump(mode="json")) == config
    assert config.summary()
    assert key in ExecutorRegistry.available_types()


@pytest.mark.parametrize(
    ("key", "values"),
    [
        ("postgres_backup", {"databases": []}),
        ("postgres_backup", {"keep_last": 0}),
        ("postgres_backup", {"backup_set": "../other"}),
        ("lake_vacuum", {"history_days": None}),
        ("lake_vacuum", {"unknown": 1}),
        (
            "lake_compaction",
            {
                "flush_inlined_data": False,
                "rewrite_deleted_rows": False,
                "merge_small_files": False,
            },
        ),
        ("missing", {}),
    ],
)
def test_invalid_settings_are_rejected(key, values) -> None:
    with pytest.raises(DefaultJobValidationError):
        parse_config(key, values)


def test_each_backup_job_gets_its_own_folder() -> None:
    first, second = (parse_config("postgres_backup", None) for _ in range(2))
    assert first.model_dump()["backup_set"] != second.model_dump()["backup_set"]


def test_graph_accepts_only_known_default_jobs_without_a_file() -> None:
    task = JobTaskInput("vacuum", "Vacuum", None, "lake_vacuum", configuration={})
    assert JobGraphService.validate_inputs((task,)) == ("vacuum",)
    for invalid in (replace(task, executor_type="python"), replace(task, file_path="a.py")):
        with pytest.raises(JobGraphValidationError, match="not a default job"):
            JobGraphService.validate_inputs((invalid,))


def test_template_is_recognized_from_the_persisted_task() -> None:
    task = JobTask(name="Vacuum", executor_type="lake_vacuum", configuration={"history_days": 5})
    job = Job(name="Vacuum", tasks=[task])
    assert template_for(job) is DEFAULT_JOBS["lake_vacuum"]
    assert config_for(job).model_dump()["history_days"] == 5
    workspace_job = Job(name="Mine", tasks=[JobTask(name="A", executor_type="sql")])
    assert template_for(workspace_job) is None


def test_executor_reports_invalid_configuration_as_an_error() -> None:
    result = ExecutorRegistry.resolve("lake_vacuum").execute("", {"history_days": 0})
    assert result["status"] == "error"
    assert "history_days" in result["output"]
