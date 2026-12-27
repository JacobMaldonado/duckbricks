"""DuckLake compaction and vacuum."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from app.config import DUCKLAKE_NAME
from app.services.default_jobs.backup_store import BackupStore, RestorePoint
from app.services.default_jobs.definitions import LakeCompactionConfig, LakeVacuumConfig

_CONFLICT_ATTEMPTS = 3
_CONFLICT_DELAY_SECONDS = 5.0


class LakeMaintenanceError(RuntimeError):
    """Raised when a DuckLake maintenance statement fails."""


class QueryExecutor(Protocol):
    """The part of the metastore manager maintenance depends on."""

    def execute_query(self, sql: str) -> dict:
        """Execute SQL and return the manager's result dictionary."""


class RestorePointSource(Protocol):
    """The part of the backup store vacuum depends on."""

    def list_restore_points(self) -> list[RestorePoint]:
        """Return every complete stored backup."""


@dataclass(frozen=True, slots=True)
class VacuumPreview:
    """What a vacuum would remove right now."""

    snapshots: int
    files: int
    orphaned_files: int
    protected_since: datetime | None


class LakeMaintenanceService:
    """Runs DuckLake maintenance through the shared metastore connection."""

    def __init__(
        self,
        executor: QueryExecutor,
        store_factory: Callable[[], RestorePointSource] = BackupStore.from_configuration,
        *,
        catalog: str = DUCKLAKE_NAME,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._executor = executor
        self._store_factory = store_factory
        self._catalog = catalog.replace("'", "''")
        self._clock = clock
        self._sleep = sleep

    def compact(self, config: LakeCompactionConfig) -> None:
        if config.flush_inlined_data:
            rows = self._call("ducklake_flush_inlined_data")
            print(f"Wrote {sum(row[2] for row in rows)} inlined row(s) to files.")
        if config.rewrite_deleted_rows:
            threshold = config.delete_threshold_percent / 100
            rows = self._call("ducklake_rewrite_data_files", f"delete_threshold => {threshold}")
            self._print_file_changes("Rewrote", rows)
        if config.merge_small_files:
            limit = config.max_merged_files_per_table
            rows = self._call(
                "ducklake_merge_adjacent_files",
                *([f"max_compacted_files => {limit}"] if limit else []),
            )
            self._print_file_changes("Merged", rows)
        print("Replaced files stay in storage until a Lake vacuum job deletes them.")

    def vacuum(self, config: LakeVacuumConfig) -> None:
        # Resolved before expiring anything: if backups cannot be listed, nothing is deleted.
        oldest_backup = self._oldest_backup()
        expired = self._expire(config, dry_run=False)
        print(f"Expired {len(expired)} snapshot(s) older than {config.history_days} days.")
        if oldest_backup:
            print(f"Keeping files needed by backups since {oldest_backup:%Y-%m-%d %H:%M} UTC.")
        cutoff = self._file_cutoff(config, oldest_backup)
        deleted = self._delete_files("ducklake_cleanup_old_files", cutoff, dry_run=False)
        print(f"Deleted {len(deleted)} obsolete file(s).")
        if config.delete_orphaned_files:
            orphans = self._delete_files("ducklake_delete_orphaned_files", cutoff, dry_run=False)
            print(f"Deleted {len(orphans)} orphaned file(s).")

    def preview_vacuum(self, config: LakeVacuumConfig) -> VacuumPreview:
        oldest_backup = self._oldest_backup()
        cutoff = self._file_cutoff(config, oldest_backup)
        orphans = (
            self._delete_files("ducklake_delete_orphaned_files", cutoff, dry_run=True)
            if config.delete_orphaned_files
            else []
        )
        return VacuumPreview(
            snapshots=len(self._expire(config, dry_run=True)),
            files=len(self._delete_files("ducklake_cleanup_old_files", cutoff, dry_run=True)),
            orphaned_files=len(orphans),
            protected_since=oldest_backup,
        )

    def _oldest_backup(self) -> datetime | None:
        """Return the oldest stored backup that contains the DuckLake catalog."""
        points = self._store_factory().list_restore_points()
        relevant = [
            point.created_at for point in points if {"duckbricks", "catalog"} & set(point.databases)
        ]
        return min(relevant, default=None)

    def _file_cutoff(self, config: LakeVacuumConfig, oldest_backup: datetime | None) -> datetime:
        """Return the time before which obsolete files may be deleted.

        A restored backup references every file that was current when it was taken. Files that
        became obsolete before the oldest backup are referenced by none of them.
        """
        cutoff = self._clock() - timedelta(days=config.grace_days)
        return min(cutoff, oldest_backup) if oldest_backup else cutoff

    def _expire(self, config: LakeVacuumConfig, *, dry_run: bool) -> list[list]:
        cutoff = self._clock() - timedelta(days=config.history_days)
        return self._call(
            "ducklake_expire_snapshots",
            f"dry_run => {str(dry_run).lower()}",
            f"older_than => {self._timestamp(cutoff)}",
        )

    def _delete_files(self, function: str, cutoff: datetime, *, dry_run: bool) -> list[list]:
        return self._call(
            function,
            f"dry_run => {str(dry_run).lower()}",
            f"older_than => {self._timestamp(cutoff)}",
        )

    def _call(self, function: str, *arguments: str) -> list[list]:
        """Call a maintenance function, retrying when another writer committed first."""
        sql = f"CALL {function}({', '.join([f"'{self._catalog}'", *arguments])})"
        for attempt in range(1, _CONFLICT_ATTEMPTS + 1):
            result = self._executor.execute_query(sql)
            if result.get("success"):
                rows: list[list] = result.get("rows", [])
                return rows
            error = str(result.get("error", "unknown error"))
            if "conflict" not in error.lower() or attempt == _CONFLICT_ATTEMPTS:
                raise LakeMaintenanceError(f"{function} failed: {error}")
            print(f"{function} conflicted with another writer; retrying.")
            self._sleep(_CONFLICT_DELAY_SECONDS * attempt)
        raise AssertionError("unreachable")

    @staticmethod
    def _timestamp(value: datetime) -> str:
        return f"TIMESTAMPTZ '{value.astimezone(UTC).isoformat(sep=' ')}'"

    @staticmethod
    def _print_file_changes(verb: str, rows: list[list]) -> None:
        for schema, table, processed, created in rows:
            print(f"{verb} {schema}.{table}: {processed} file(s) into {created}.")
        if not rows:
            print(f"{verb} nothing; no files needed it.")
