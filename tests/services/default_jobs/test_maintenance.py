"""Tests for compaction and vacuum against a real, temporary DuckLake."""

import time
from datetime import UTC, datetime, timedelta

import duckdb
import pytest

from app.services.default_jobs.backup_store import RestorePoint
from app.services.default_jobs.definitions import LakeCompactionConfig, LakeVacuumConfig
from app.services.default_jobs.maintenance_service import (
    LakeMaintenanceError,
    LakeMaintenanceService,
)


class Lake:
    """A minimal stand-in for the metastore manager."""

    def __init__(self, root) -> None:
        self._root = root
        self.connection = duckdb.connect()
        self.connection.execute("INSTALL ducklake; LOAD ducklake")
        self.connection.execute(
            f"ATTACH 'ducklake:{root}/meta.ducklake' AS lake "
            f"(DATA_PATH '{root}/data/', DATA_INLINING_ROW_LIMIT 10)"
        )

    def execute_query(self, sql: str) -> dict:
        try:
            rows = [list(row) for row in self.connection.execute(sql).fetchall()]
            return {"success": True, "rows": rows}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def files(self) -> int:
        return len(list(self._root.glob("data/**/*.parquet")))


class Backups:
    def __init__(self, *created: datetime, databases: tuple[str, ...] = ("duckbricks",)) -> None:
        names = (*(f"{name}.dump" for name in databases), "manifest.json")
        self._points = [RestorePoint("set", moment, 1, names) for moment in created]

    def list_restore_points(self) -> list[RestorePoint]:
        return self._points


@pytest.fixture
def lake(tmp_path) -> Lake:
    instance = Lake(tmp_path)
    instance.connection.execute("CREATE TABLE lake.events (id INTEGER)")
    for start in range(5):
        instance.connection.execute(
            f"INSERT INTO lake.events SELECT range + {start * 1000} FROM range(1000)"
        )
    instance.connection.execute("INSERT INTO lake.events VALUES (9999)")
    instance.connection.execute("DELETE FROM lake.events WHERE id < 800")
    return instance


def maintenance(lake: Lake, backups: Backups, days_later: int = 60) -> LakeMaintenanceService:
    clock = datetime.now(UTC) + timedelta(days=days_later)
    return LakeMaintenanceService(
        lake, lambda: backups, catalog="lake", clock=lambda: clock, sleep=lambda _: None
    )


def total(lake: Lake) -> tuple | None:
    return lake.connection.execute("SELECT count(*), sum(id) FROM lake.events").fetchone()


def test_compaction_then_vacuum_shrinks_storage_without_losing_rows(lake) -> None:
    before = total(lake)
    maintenance(lake, Backups()).compact(LakeCompactionConfig())
    assert total(lake) == before
    preview = maintenance(lake, Backups()).preview_vacuum(LakeVacuumConfig())
    assert preview.snapshots > 0 and preview.files > 0
    files_before = lake.files()
    maintenance(lake, Backups()).vacuum(LakeVacuumConfig())
    assert lake.files() < files_before
    assert lake.files() == 1
    assert total(lake) == before


def test_vacuum_keeps_every_file_a_stored_backup_needs(lake) -> None:
    backup_taken = datetime.now(UTC)
    time.sleep(0.01)
    maintenance(lake, Backups()).compact(LakeCompactionConfig())
    files = lake.files()
    maintenance(lake, Backups(backup_taken)).vacuum(LakeVacuumConfig(delete_orphaned_files=True))
    assert lake.files() == files

    prefect_only = Backups(backup_taken, databases=("prefect",))
    maintenance(lake, prefect_only).vacuum(LakeVacuumConfig())
    assert lake.files() == 1


def test_vacuum_respects_history_and_grace_periods(lake) -> None:
    maintenance(lake, Backups()).compact(LakeCompactionConfig())
    files = lake.files()
    preview = maintenance(lake, Backups(), days_later=3).preview_vacuum(LakeVacuumConfig())
    assert (preview.snapshots, preview.files) == (0, 0)
    maintenance(lake, Backups(), days_later=3).vacuum(LakeVacuumConfig())
    assert lake.files() == files


def test_vacuum_deletes_nothing_when_backups_cannot_be_listed(lake) -> None:
    def unavailable():
        raise ConnectionError("storage offline")

    service = LakeMaintenanceService(
        lake, unavailable, catalog="lake", clock=lambda: datetime.now(UTC) + timedelta(days=60)
    )
    before = lake.connection.execute("SELECT count(*) FROM ducklake_snapshots('lake')").fetchone()
    with pytest.raises(ConnectionError):
        service.vacuum(LakeVacuumConfig())
    after = lake.connection.execute("SELECT count(*) FROM ducklake_snapshots('lake')").fetchone()
    assert before == after


def test_only_transaction_conflicts_are_retried() -> None:
    class Flaky:
        def __init__(self, *errors: str) -> None:
            self.errors = list(errors)
            self.calls = 0

        def execute_query(self, sql: str) -> dict:
            self.calls += 1
            if self.errors:
                return {"success": False, "error": self.errors.pop(0)}
            return {"success": True, "rows": []}

    config = LakeCompactionConfig(flush_inlined_data=False, rewrite_deleted_rows=False)
    flaky = Flaky("Transaction conflict on table 1")
    LakeMaintenanceService(flaky, Backups, sleep=lambda _: None).compact(config)
    assert flaky.calls == 2

    broken = Flaky("Out of memory")
    with pytest.raises(LakeMaintenanceError, match="Out of memory"):
        LakeMaintenanceService(broken, Backups, sleep=lambda _: None).compact(config)
    assert broken.calls == 1
