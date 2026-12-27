"""Create and edit forms for default jobs."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from nicegui import run, ui

from app.config import STORAGE_BACKEND, RuntimeConfiguration
from app.services.database.models.app import Job
from app.services.default_jobs.backup_store import backup_location
from app.services.default_jobs.definitions import (
    DEFAULT_JOBS,
    DefaultJobConfig,
    DefaultJobTemplate,
    DefaultJobValidationError,
    LakeCompactionConfig,
    LakeVacuumConfig,
    PostgresBackupConfig,
    parse_config,
)
from app.services.default_jobs.job_factory import DefaultJobService, config_for
from app.services.default_jobs.maintenance_service import LakeMaintenanceService
from app.services.jobs import JobService
from app.services.jobs.schedule_service import JobScheduleService
from app.services.metastore import manager
from app.ui.components.cron_schedule_builder import CronScheduleBuilder
from app.ui.components.layout import layout_frame

DEFAULT_JOB_CSS = """
<style>
.default-job-page { min-height: calc(100vh - 64px); background: #fafafa; }
.default-job-grid {
    display: grid;
    grid-template-columns: minmax(0, 1.6fr) minmax(280px, 1fr);
    align-items: start;
}
@media (max-width: 900px) { .default-job-grid { grid-template-columns: minmax(0, 1fr); } }
</style>
"""

_BACKUP_DATABASES = {
    "duckbricks": ("DuckBricks", "Table catalog, jobs, query tabs, Git connections"),
    "prefect": ("Prefect", "Deployments, schedules, run history"),
}


class DefaultJobEditorPage:
    """Edits one default job; the settings card depends on its template."""

    def __init__(
        self, job_service: JobService, template: DefaultJobTemplate, job: Job | None = None
    ) -> None:
        self._service = DefaultJobService(job_service)
        self._template = template
        self._job = job
        config = config_for(job) if job else template.config_type()
        self._values: dict[str, Any] = config.model_dump()
        self._name = job.name if job else template.title
        self._schedule: CronScheduleBuilder | None = None
        self._summary: ui.column | None = None

    def render(self) -> None:
        layout_frame("Jobs")
        ui.add_head_html(DEFAULT_JOB_CSS)
        with ui.column().classes("w-full default-job-page gap-4 q-pa-lg"):
            with ui.row().classes("w-full items-center gap-3 no-wrap"):
                ui.button(icon="arrow_back", on_click=self._leave).props(
                    "flat round color=grey-7 aria-label=Back"
                )
                with ui.column().classes("gap-0"):
                    ui.label(
                        f"Edit {self._job.name}" if self._job else f"Set up {self._template.title}"
                    ).classes("text-h5 text-weight-medium")
                    ui.label(self._template.description).classes("text-body2 text-grey-7")
            with ui.element("div").classes("w-full default-job-grid gap-4"):
                with ui.column().classes("w-full gap-4"):
                    self._render_settings()
                    self._schedule = CronScheduleBuilder(
                        self._job.schedule_cron if self._job else self._template.default_cron,
                        self._job.schedule_timezone if self._job else "UTC",
                        is_enabled=self._job.is_enabled if self._job else True,
                        on_change=self._refresh_summary,
                    )
                    self._schedule.render()
                with ui.card().classes("w-full q-pa-md gap-3"):
                    self._section("Summary", self._template.icon)
                    self._summary = ui.column().classes("w-full gap-2")
                    ui.button(
                        "Save changes" if self._job else "Create job", on_click=self._save
                    ).props("color=primary").classes("w-full")
        self._refresh_summary()

    def _render_settings(self) -> None:
        with ui.card().classes("w-full q-pa-md gap-3"):
            self._section("Details", "edit_note")
            ui.input("Job name").bind_value(self, "_name").props("outlined dense").classes("w-full")
        renderers: dict[type[DefaultJobConfig], Callable[[], None]] = {
            PostgresBackupConfig: self._render_backup,
            LakeCompactionConfig: self._render_compaction,
            LakeVacuumConfig: self._render_vacuum,
        }
        renderers[self._template.config_type]()

    def _render_backup(self) -> None:
        with ui.card().classes("w-full q-pa-md gap-3"):
            self._section("What to back up", "storage")
            for name, (label, detail) in _BACKUP_DATABASES.items():
                with ui.row().classes("w-full items-center gap-x-2 gap-y-0"):
                    ui.checkbox(
                        label,
                        value=name in self._values["databases"],
                        on_change=lambda event, key=name: self._toggle_database(key, event.value),
                    )
                    ui.label(detail).classes("text-caption text-grey-7")
            location = backup_location(RuntimeConfiguration.current().data_path)
            ui.label(f"Stored in {location}/ using your storage settings.").classes(
                "text-body2 text-grey-7"
            ).style("overflow-wrap: anywhere")
            if STORAGE_BACKEND.lower() == "local":
                self._warning("Backups on this computer's disk won't survive losing the computer.")
        with ui.card().classes("w-full q-pa-md gap-3"):
            self._section("How many to keep", "inventory_2")
            with ui.row().classes("w-full gap-3"):
                self._number("Backups to keep", "keep_last")
                self._number("Delete after (days)", "max_age_days", optional=True)
                self._number("Storage limit (MB)", "max_size_mb", optional=True)
            self._hint("The strictest limit wins. The newest backup is never deleted.")

    def _render_compaction(self) -> None:
        with ui.card().classes("w-full q-pa-md gap-3"):
            self._section("Steps", "compress")
            self._toggle("Merge small files", "merge_small_files")
            self._toggle("Rewrite files that contain many deleted rows", "rewrite_deleted_rows")
            self._toggle(
                "Write small inserts held in PostgreSQL to Parquet files", "flush_inlined_data"
            )
            with ui.row().classes("w-full gap-3"):
                self._number("Rewrite when deleted rows reach (%)", "delete_threshold_percent")
                self._number(
                    "Most merged files per table", "max_merged_files_per_table", optional=True
                )
            self._hint(
                "Compaction keeps every row. It uses extra storage until a Lake vacuum job "
                "deletes the replaced files."
            )

    def _render_vacuum(self) -> None:
        with ui.card().classes("w-full q-pa-md gap-3"):
            self._section("What to keep", "history")
            with ui.row().classes("w-full gap-3"):
                self._number("Table history (days)", "history_days")
                self._number("Wait before deleting files (days)", "grace_days")
            self._hint(
                "You can't query or roll back to table versions older than the history. Files "
                "needed by your stored backups are always kept."
            )
            self._toggle("Also delete orphaned files", "delete_orphaned_files")
            self._warning(
                "Orphaned files are Parquet files in the data folder that this catalog doesn't "
                "know. Leave this off if anything else writes to that folder."
            )
            preview = ui.column().classes("w-full gap-1")
            ui.button(
                "Preview", icon="visibility", on_click=lambda: self._preview_vacuum(preview)
            ).props("outline color=primary").classes("self-start")

    async def _preview_vacuum(self, container: ui.column) -> None:
        try:
            config = parse_config(self._template.key, self._values)
            assert isinstance(config, LakeVacuumConfig)
        except DefaultJobValidationError as exc:
            ui.notification(str(exc), type="negative")
            return
        container.clear()
        with container:
            ui.spinner("dots", color="primary", size="32px")
        try:
            result = await run.io_bound(LakeMaintenanceService(manager).preview_vacuum, config)
        except Exception as exc:
            lines = [f"Preview failed: {exc}"]
        else:
            lines = [
                f"Would expire {result.snapshots:,} snapshots and delete {result.files:,} files "
                "that are already obsolete."
            ]
            if config.delete_orphaned_files:
                lines.append(f"Would delete {result.orphaned_files:,} orphaned files.")
            if result.protected_since:
                lines.append(
                    f"Files needed by backups since {result.protected_since:%b %d, %Y} are kept."
                )
        container.clear()
        with container:
            for line in lines:
                ui.label(line).classes("text-body2")

    def _toggle_database(self, name: str, selected: bool) -> None:
        chosen = (
            {*self._values["databases"], name}
            if selected
            else {key for key in self._values["databases"] if key != name}
        )
        self._set("databases", [key for key in _BACKUP_DATABASES if key in chosen])

    def _toggle(self, label: str, key: str) -> None:
        ui.checkbox(
            label, value=self._values[key], on_change=lambda event: self._set(key, event.value)
        )

    def _number(self, label: str, key: str, *, optional: bool = False) -> None:
        control = (
            ui.number(
                label,
                value=self._values[key],
                min=1,
                precision=0,
                placeholder="No limit" if optional else None,
                on_change=lambda event: self._set(
                    key, None if event.value is None else int(event.value)
                ),
            )
            .props("outlined dense stack-label" + (" clearable" if optional else ""))
            .classes("col")
        )
        control.style("min-width: 190px")

    def _set(self, key: str, value: Any) -> None:
        self._values[key] = value
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        if not self._summary or not self._schedule:
            return
        self._summary.clear()
        with self._summary:
            try:
                config = parse_config(self._template.key, self._values)
                cron, timezone = self._schedule.cron_expression, self._schedule.timezone
                JobScheduleService.validate(cron, timezone)
            except ValueError as exc:
                ui.label(str(exc)).classes("text-body2 text-negative")
                return
            schedule = JobScheduleService.describe(cron, timezone)
            if cron and not self._schedule.is_enabled:
                schedule += " (paused)"
            for label, value in (("Schedule", schedule), *config.summary()):
                with ui.row().classes("w-full items-start justify-between no-wrap gap-3"):
                    ui.label(label).classes("text-body2 text-grey-7")
                    ui.label(value).classes("text-body2 text-weight-medium text-right")

    def _save(self) -> None:
        assert self._schedule is not None
        try:
            job = self._service.save(
                self._template,
                parse_config(self._template.key, self._values),
                name=self._name or "",
                schedule_cron=self._schedule.cron_expression,
                schedule_timezone=self._schedule.timezone,
                is_enabled=self._schedule.is_enabled,
                job=self._job,
            )
        except Exception as exc:
            ui.notification(f"Could not save job: {exc}", type="negative")
            return
        ui.notification(f"Job '{job.name}' saved.", type="positive")
        ui.navigate.to(f"/jobs/{job.id}")

    def _leave(self) -> None:
        ui.navigate.to(f"/jobs/{self._job.id}" if self._job else "/jobs?tab=default")

    @staticmethod
    def _section(title: str, icon: str) -> None:
        with ui.row().classes("items-center gap-2"):
            ui.icon(icon, color="primary")
            ui.label(title).classes("text-subtitle1 text-weight-medium")

    @staticmethod
    def _hint(text: str) -> None:
        ui.label(text).classes("text-body2 text-grey-7")

    @staticmethod
    def _warning(text: str) -> None:
        with ui.row().classes("w-full items-center gap-2 no-wrap q-pa-sm bg-orange-1 rounded"):
            ui.icon("warning", color="orange-8")
            ui.label(text).classes("text-body2 text-orange-10")


def default_job_editor_page(template_key: str) -> None:
    """Render the create route for a default job."""
    template = DEFAULT_JOBS.get(template_key)
    if template is None:
        ui.navigate.to("/jobs?tab=default")
        return
    DefaultJobEditorPage(JobService(), template).render()
