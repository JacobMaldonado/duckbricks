"""Catalog of default jobs and their validated configuration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

DatabaseName = Literal["duckbricks", "prefect"]


class DefaultJobValidationError(ValueError):
    """Raised with a readable message when a default-job configuration is invalid."""


class DefaultJobConfig(BaseModel):
    """Base for the settings persisted with a default job's single task."""

    model_config = ConfigDict(extra="forbid")

    def summary(self) -> tuple[tuple[str, str], ...]:
        """Return label/value pairs describing the configuration."""
        raise NotImplementedError


def _all_databases() -> list[DatabaseName]:
    return ["duckbricks", "prefect"]


def _new_backup_set() -> str:
    return f"backup-{uuid4().hex[:12]}"


class PostgresBackupConfig(DefaultJobConfig):
    """Databases to dump and the limits applied to this job's stored backups.

    ``backup_set`` names the job's storage folder. It is random rather than derived from the
    job ID so a fresh installation sharing the same storage can never prune older backups.
    """

    databases: list[DatabaseName] = Field(default_factory=_all_databases, min_length=1)
    keep_last: int = Field(default=14, ge=1, le=1000)
    max_age_days: int | None = Field(default=None, ge=1, le=3650)
    max_size_mb: int | None = Field(default=500, ge=1)
    backup_set: str = Field(default_factory=_new_backup_set, pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")

    def summary(self) -> tuple[tuple[str, str], ...]:
        labels = {"duckbricks": "DuckBricks", "prefect": "Prefect"}
        limits = [f"last {self.keep_last}"]
        if self.max_age_days:
            limits.append(f"up to {self.max_age_days} days old")
        if self.max_size_mb:
            limits.append(f"{self.max_size_mb} MB total")
        return (
            ("Databases", ", ".join(labels[name] for name in self.databases)),
            ("Keeps", ", ".join(limits)),
        )


class LakeCompactionConfig(DefaultJobConfig):
    """Which DuckLake compaction steps run."""

    flush_inlined_data: bool = True
    rewrite_deleted_rows: bool = True
    delete_threshold_percent: int = Field(default=25, ge=1, le=100)
    merge_small_files: bool = True
    max_merged_files_per_table: int | None = Field(default=None, ge=1, le=10_000)

    def summary(self) -> tuple[tuple[str, str], ...]:
        steps = []
        if self.flush_inlined_data:
            steps.append("write inlined rows to files")
        if self.rewrite_deleted_rows:
            steps.append(f"rewrite files with {self.delete_threshold_percent}%+ deleted rows")
        if self.merge_small_files:
            steps.append("merge small files")
        limit = self.max_merged_files_per_table
        return (
            ("Steps", ", ".join(steps).capitalize() or "None"),
            ("Merge limit", f"{limit} new files per table" if limit else "No limit"),
        )


class LakeVacuumConfig(DefaultJobConfig):
    """How much DuckLake history to keep and when obsolete files may be deleted."""

    history_days: int = Field(default=30, ge=1, le=3650)
    grace_days: int = Field(default=7, ge=1, le=365)
    delete_orphaned_files: bool = False

    def summary(self) -> tuple[tuple[str, str], ...]:
        return (
            ("Table history", f"Last {self.history_days} days"),
            ("Deletes obsolete files", f"After {self.grace_days} days"),
            ("Orphaned files", "Deleted" if self.delete_orphaned_files else "Left alone"),
        )


@dataclass(frozen=True, slots=True)
class DefaultJobTemplate:
    """A predefined job. ``key`` doubles as the task's executor type."""

    key: str
    title: str
    icon: str
    description: str
    default_cron: str
    config_type: type[DefaultJobConfig]


POSTGRES_BACKUP = DefaultJobTemplate(
    key="postgres_backup",
    title="PostgreSQL backup",
    icon="backup",
    description="Back up the DuckBricks and Prefect databases to your configured storage.",
    default_cron="0 3 * * *",
    config_type=PostgresBackupConfig,
)
LAKE_COMPACTION = DefaultJobTemplate(
    key="lake_compaction",
    title="Lake compaction",
    icon="compress",
    description="Merge small Parquet files and drop deleted rows so queries read less.",
    default_cron="0 4 * * *",
    config_type=LakeCompactionConfig,
)
LAKE_VACUUM = DefaultJobTemplate(
    key="lake_vacuum",
    title="Lake vacuum",
    icon="cleaning_services",
    description="Expire old table history and delete files that nothing uses anymore.",
    default_cron="0 5 * * 0",
    config_type=LakeVacuumConfig,
)

DEFAULT_JOBS: dict[str, DefaultJobTemplate] = {
    template.key: template for template in (POSTGRES_BACKUP, LAKE_COMPACTION, LAKE_VACUUM)
}


def parse_config(key: str, values: dict[str, Any] | None) -> DefaultJobConfig:
    """Validate raw settings for a default job."""
    template = DEFAULT_JOBS.get(key)
    if template is None:
        raise DefaultJobValidationError(f"Unknown default job '{key}'.")
    try:
        config = template.config_type.model_validate(values or {})
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors()
        )
        raise DefaultJobValidationError(f"Invalid {template.title} settings: {details}") from exc
    if isinstance(config, LakeCompactionConfig) and not (
        config.flush_inlined_data or config.rewrite_deleted_rows or config.merge_small_files
    ):
        raise DefaultJobValidationError("Choose at least one compaction step.")
    return config
