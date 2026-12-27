"""Creates PostgreSQL backups and applies their retention limits."""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.config import VERSION
from app.services.default_jobs.backup_store import MANIFEST_NAME, BackupStore, RestorePoint
from app.services.default_jobs.databases import DatabaseTarget, resolve_targets
from app.services.default_jobs.definitions import PostgresBackupConfig

_log = logging.getLogger(__name__)

_ABANDONED_AFTER = timedelta(days=1)


class BackupError(RuntimeError):
    """Raised when a backup could not be created or restored."""


def run_postgres_tool(command: Sequence[str], environment: dict[str, str]) -> str:
    """Run a PostgreSQL client program and return its output."""
    if shutil.which(command[0]) is None:
        raise BackupError(f"'{command[0]}' is not installed. Rebuild the DuckBricks image.")
    result = subprocess.run(  # noqa: S603
        command, env=environment, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise BackupError(f"{command[0]} failed: {result.stderr.strip() or 'unknown error'}")
    return result.stdout


def sha256_of(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def select_expired(
    restore_points: Sequence[RestorePoint],
    config: PostgresBackupConfig,
    now: datetime,
) -> list[RestorePoint]:
    """Return backups outside any limit. The newest backup is always kept."""
    ordered = sorted(restore_points, key=lambda point: point.created_at, reverse=True)
    max_bytes = config.max_size_mb * 1024 * 1024 if config.max_size_mb else None
    total_bytes = 0
    for index, point in enumerate(ordered):
        total_bytes += point.size_bytes
        too_many = index >= config.keep_last
        too_old = bool(
            config.max_age_days and now - point.created_at > timedelta(days=config.max_age_days)
        )
        too_large = max_bytes is not None and total_bytes > max_bytes
        if index > 0 and (too_many or too_old or too_large):
            return ordered[index:]
    return []


class PostgresBackupService:
    """Dumps the configured databases, stores them, then prunes older backups."""

    def __init__(
        self,
        store: BackupStore,
        *,
        targets: Callable[[Sequence[str]], list[DatabaseTarget]] = resolve_targets,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._targets = targets
        self._clock = clock

    def run(self, config: PostgresBackupConfig) -> RestorePoint:
        # Taken before pg_dump starts: vacuum relies on it never being later than the dump.
        started_at = self._clock().replace(microsecond=0)
        run = RestorePoint(config.backup_set, started_at, 0, ())
        uploaded: list[str] = []
        try:
            point = self._create(config, run, uploaded)
        except Exception:
            self._discard(run, uploaded)
            raise
        print(f"Backup {point.backup_id} stored ({point.size_bytes / 1024 / 1024:.1f} MB).")
        self.prune(config)
        return point

    def prune(self, config: PostgresBackupConfig) -> list[RestorePoint]:
        """Delete this job's expired backups and leftovers of interrupted runs."""
        now = self._clock()
        runs = self._store.list_runs(config.backup_set)
        complete = [run for run in runs if run.is_complete]
        abandoned = [
            run for run in runs if not run.is_complete and now - run.created_at > _ABANDONED_AFTER
        ]
        expired = select_expired(complete, config, now)
        for run in [*expired, *abandoned]:
            self._store.delete_run(run)
            print(f"Deleted old backup {run.backup_id}.")
        print(f"{len(complete) - len(expired)} backup(s) kept in {self._store.location}.")
        return expired

    def _create(
        self, config: PostgresBackupConfig, run: RestorePoint, uploaded: list[str]
    ) -> RestorePoint:
        entries: list[dict[str, object]] = []
        with tempfile.TemporaryDirectory(prefix="duckbricks-backup-") as directory:
            for target in self._targets(config.databases):
                print(f"Backing up database '{target.database}'.")
                dump = Path(directory) / f"{target.name}.dump"
                run_postgres_tool(
                    ["pg_dump", "--format=custom", "--no-owner", "--file", str(dump)],
                    target.environment(),
                )
                run_postgres_tool(["pg_restore", "--list", str(dump)], target.environment())
                entries.append(
                    {
                        "name": target.name,
                        "file": dump.name,
                        "size_bytes": dump.stat().st_size,
                        "sha256": sha256_of(dump),
                    }
                )
                uploaded.append(dump.name)
                self._store.put(f"{run.backup_id}/{dump.name}", dump)

        manifest = {
            "format": 1,
            "created_at": run.created_at.isoformat(),
            "duckbricks_version": VERSION,
            "databases": entries,
        }
        content = json.dumps(manifest, indent=2).encode()
        self._store.put(f"{run.backup_id}/{MANIFEST_NAME}", content)
        size = len(content) + sum(int(str(entry["size_bytes"])) for entry in entries)
        return RestorePoint(run.backup_set, run.created_at, size, (*uploaded, MANIFEST_NAME))

    def _discard(self, run: RestorePoint, uploaded: list[str]) -> None:
        if not uploaded:
            return
        partial = RestorePoint(run.backup_set, run.created_at, 0, tuple(uploaded))
        try:
            self._store.delete_run(partial)
        except Exception as exc:
            _log.warning("Could not remove incomplete backup %s: %s", run.backup_id, exc)
