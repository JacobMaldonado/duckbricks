"""Contract tests for the default-jobs UI."""

from datetime import UTC, datetime
from types import SimpleNamespace

from app.services.database.models.app import Job, JobTask
from app.services.default_jobs.backup_store import RestorePoint
from app.services.jobs.models import JobTaskInput
from app.services.jobs.schedule_service import JobScheduleService
from app.ui.components.cron_schedule_builder import CronScheduleBuilder
from app.ui.components.default_jobs_gallery import DefaultJobsGallery
from app.ui.components.job_flow_diagram import JobFlowDiagram
from app.ui.components.restore_points import format_size, restore_command


def test_gallery_groups_configured_jobs_by_template() -> None:
    backup = Job(
        name="Nightly",
        tasks=[JobTask(name="Backup", executor_type="postgres_backup", configuration={})],
    )
    workspace_job = Job(name="Mine", tasks=[JobTask(name="A", executor_type="sql")])
    gallery = DefaultJobsGallery([backup, workspace_job])
    assert dict(gallery._configured) == {"postgres_backup": [backup]}


def test_built_in_tasks_are_labeled_in_the_flow() -> None:
    task = JobTaskInput("vacuum", "Vacuum", None, "lake_vacuum", configuration={})
    assert "Built-in" in JobFlowDiagram.build_mermaid((task,))


def test_restore_command_names_the_exact_backup() -> None:
    point = RestorePoint("mine", datetime(2026, 12, 27, 3, tzinfo=UTC), 1, ("manifest.json",))
    assert restore_command(point).endswith("python -m app.restore_backup mine/20261227T030000Z")


def test_sizes_are_readable() -> None:
    assert format_size(512 * 1024) == "512 KB"
    assert format_size(1_561_821) == "1.5 MB"
    assert format_size(3 * 1024**3) == "3.0 GB"


def test_weekly_schedule_can_run_on_sunday(monkeypatch) -> None:
    builder = CronScheduleBuilder("0 5 * * 0", "UTC", is_enabled=True)
    monkeypatch.setattr(builder, "_mode_select", SimpleNamespace(value="Weekly"))
    monkeypatch.setattr(builder, "_weekday_select", SimpleNamespace(value=0))
    assert builder.cron_expression == "0 5 * * 0"
    assert JobScheduleService.describe("0 5 * * 0", "UTC") == "Weekly on Sunday at 05:00 · UTC"
    assert JobScheduleService.describe("0 5 * * 1-5", "UTC").startswith("Weekly on day 1-5")
