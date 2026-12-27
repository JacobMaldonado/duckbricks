"""Executors for DuckBricks' built-in default jobs."""

from __future__ import annotations

from abc import abstractmethod
from typing import Any

from app.services.default_jobs.backup_service import PostgresBackupService
from app.services.default_jobs.backup_store import BackupStore
from app.services.default_jobs.definitions import (
    LAKE_COMPACTION,
    LAKE_VACUUM,
    POSTGRES_BACKUP,
    LakeCompactionConfig,
    LakeVacuumConfig,
    PostgresBackupConfig,
    parse_config,
)
from app.services.default_jobs.maintenance_service import LakeMaintenanceService
from app.services.jobs.executors.base import TaskExecutor
from app.services.metastore import manager


class DefaultJobExecutor(TaskExecutor):
    """Validates the persisted configuration, passed as context, before running."""

    key: str

    def execute(
        self, content: str, context: dict[str, Any], file_path: str | None = None
    ) -> dict[str, Any]:
        try:
            self._run(parse_config(self.key, context))
        except Exception as exc:
            return {"status": "error", "output": str(exc) or type(exc).__name__}
        return {"status": "success", "output": "Completed."}

    @abstractmethod
    def _run(self, config: Any) -> None:
        """Perform the job, printing progress for the Prefect log."""


class PostgresBackupExecutor(DefaultJobExecutor):
    key = POSTGRES_BACKUP.key

    def _run(self, config: PostgresBackupConfig) -> None:
        PostgresBackupService(BackupStore.from_configuration()).run(config)


class LakeCompactionExecutor(DefaultJobExecutor):
    key = LAKE_COMPACTION.key

    def _run(self, config: LakeCompactionConfig) -> None:
        LakeMaintenanceService(manager).compact(config)


class LakeVacuumExecutor(DefaultJobExecutor):
    key = LAKE_VACUUM.key

    def _run(self, config: LakeVacuumConfig) -> None:
        LakeMaintenanceService(manager).vacuum(config)
