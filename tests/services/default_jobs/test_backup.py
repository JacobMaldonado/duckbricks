"""Tests for backup storage, retention, and database resolution."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.config import RuntimeConfiguration
from app.services.default_jobs import backup_service, restore_service
from app.services.default_jobs.backup_service import (
    BackupError,
    PostgresBackupService,
    select_expired,
)
from app.services.default_jobs.backup_store import BackupStore, RestorePoint, backup_location
from app.services.default_jobs.databases import DatabaseTarget, resolve_targets
from app.services.default_jobs.definitions import PostgresBackupConfig
from app.services.default_jobs.restore_service import RestoreService

NOW = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)
MB = 1024 * 1024


def configuration(**overrides) -> RuntimeConfiguration:
    values = {
        "database_url": "postgresql://app:secret@db:5432/duckbricks",
        "storage_backend": "local",
        "data_path": "/data/parquet/",
        "ducklake_pg_host": "db",
        "ducklake_pg_port": 5432,
        "ducklake_pg_database": "duckbricks",
        "ducklake_pg_user": "app",
        "ducklake_pg_password": "secret",
        "marimo_internal_url": "http://marimo",
        "prefect_internal_url": "http://prefect",
        "prefect_external_url": "http://prefect",
    }
    return RuntimeConfiguration(**{**values, **overrides})


@pytest.fixture
def store(tmp_path) -> BackupStore:
    return BackupStore.from_configuration(configuration(data_path=f"{tmp_path}/lake/"))


@pytest.fixture
def fake_dump(monkeypatch):
    """Replace PostgreSQL tools with a stub that writes the requested dump file."""
    calls: list[list[str]] = []

    def run(command, environment):
        calls.append([*command, environment["PGDATABASE"]])
        if command[0] == "pg_dump":
            Path(command[-1]).write_bytes(b"dump of " + environment["PGDATABASE"].encode())
        return ""

    monkeypatch.setattr(backup_service, "run_postgres_tool", run)
    return calls


def service(store: BackupStore, now: datetime = NOW) -> PostgresBackupService:
    return PostgresBackupService(
        store, targets=lambda names: resolve_targets(names, configuration(), ""), clock=lambda: now
    )


@pytest.mark.parametrize(
    ("data_path", "expected"),
    [
        ("s3://finance/duckbricks/", "s3://finance/duckbricks-backups"),
        ("s3://bucket/lake/prod/", "s3://bucket/lake/prod-backups"),
        ("s3://bucket/", "s3://bucket/duckbricks-backups"),
        ("/data/parquet/", "/data/parquet-backups"),
    ],
)
def test_backups_live_beside_the_data_folder(data_path, expected) -> None:
    assert backup_location(data_path) == expected


@pytest.mark.parametrize(
    "overrides",
    [
        {"storage_backend": "s3"},
        {"storage_backend": "r2", "r2_account_id": "account"},
        {"storage_backend": "minio", "minio_endpoint": "http://minio:9000"},
        {"storage_backend": "gcs", "data_path": "gs://b/lake/", "gcs_key_id": "k"},
        {"storage_backend": "azure", "data_path": "az://c/lake/", "azure_account": "acct"},
        {
            "storage_backend": "azure",
            "data_path": "az://c/lake/",
            "azure_connection_string": "AccountName=acct;AccountKey=a2V5PT0=;EndpointSuffix=x",
        },
    ],
)
def test_every_remote_backend_builds_a_store(overrides) -> None:
    values = {
        "data_path": "s3://b/lake/",
        "aws_access_key_id": "k",
        "aws_secret_access_key": "s",
        "gcs_secret": "s",
        "azure_key": "a2V5",
        **overrides,
    }
    assert BackupStore.from_configuration(configuration(**values)).location.endswith("lake-backups")


def points(*sizes_mb: int) -> list[RestorePoint]:
    return [
        RestorePoint("set", NOW - timedelta(days=index), size * MB, ("manifest.json",))
        for index, size in enumerate(sizes_mb)
    ]


@pytest.mark.parametrize(
    ("limits", "kept"),
    [
        ({"keep_last": 3, "max_size_mb": None}, 3),
        ({"keep_last": 10, "max_size_mb": 25}, 2),
        ({"keep_last": 10, "max_size_mb": None, "max_age_days": 1}, 2),
        ({"keep_last": 2, "max_size_mb": 45, "max_age_days": 3}, 2),
        ({"keep_last": 10, "max_size_mb": 1}, 1),
    ],
)
def test_strictest_limit_wins_and_newest_backup_survives(limits, kept) -> None:
    stored = points(10, 10, 10, 10, 10)
    expired = select_expired(stored, PostgresBackupConfig(**limits), NOW)
    assert expired == stored[kept:]


def test_an_old_only_backup_is_never_expired() -> None:
    old = [RestorePoint("set", NOW - timedelta(days=900), MB, ("manifest.json",))]
    assert select_expired(old, PostgresBackupConfig(max_age_days=1), NOW) == []


def test_run_stores_a_complete_backup_with_checksums(store, fake_dump) -> None:
    point = service(store).run(PostgresBackupConfig(backup_set="mine"))
    listed = store.list_restore_points()
    assert listed == [point.__class__("mine", NOW, point.size_bytes, tuple(sorted(point.files)))]
    assert listed[0].databases == ("duckbricks", "prefect")
    manifest = json.loads(store.read(f"{point.backup_id}/manifest.json"))
    assert all(len(entry["sha256"]) == 64 for entry in manifest["databases"])
    assert not any("secret" in argument for call in fake_dump for argument in call)


def test_pruning_never_touches_another_jobs_backups(store, fake_dump) -> None:
    config = PostgresBackupConfig(backup_set="mine", keep_last=1)
    service(store, NOW - timedelta(days=9)).run(PostgresBackupConfig(backup_set="other"))
    service(store, NOW - timedelta(days=1)).run(config)
    service(store).run(config)
    remaining = {(p.backup_set, p.created_at) for p in store.list_runs()}
    assert remaining == {("mine", NOW), ("other", NOW - timedelta(days=9))}


def test_failed_backup_leaves_nothing_behind_and_keeps_older_ones(
    store, fake_dump, monkeypatch
) -> None:
    config = PostgresBackupConfig(backup_set="mine", keep_last=1)
    service(store, NOW - timedelta(days=1)).run(config)
    working = backup_service.run_postgres_tool

    def fail_on_prefect(command, environment):
        if environment["PGDATABASE"] == "prefect":
            raise BackupError("no such database")
        return working(command, environment)

    monkeypatch.setattr(backup_service, "run_postgres_tool", fail_on_prefect)
    with pytest.raises(BackupError):
        service(store).run(config)
    assert [run.created_at for run in store.list_runs()] == [NOW - timedelta(days=1)]


def test_interrupted_runs_are_hidden_then_cleaned_up(store, fake_dump) -> None:
    store.put("mine/20261201T000000Z/duckbricks.dump", b"partial")
    assert store.list_restore_points() == []
    service(store).run(PostgresBackupConfig(backup_set="mine"))
    assert [run.created_at for run in store.list_runs()] == [NOW]


def test_catalog_is_added_only_when_it_is_a_separate_database() -> None:
    same = resolve_targets(["duckbricks", "prefect"], configuration(), "")
    assert [(target.name, target.database) for target in same] == [
        ("duckbricks", "duckbricks"),
        ("prefect", "prefect"),
    ]
    split = resolve_targets(["duckbricks"], configuration(ducklake_pg_host="elsewhere"), "")
    assert [target.name for target in split] == ["duckbricks", "catalog"]
    custom = resolve_targets(["prefect"], configuration(), "postgresql+asyncpg://u:p@h/orchestr")
    assert custom[0].location == ("h", 5432, "orchestr")
    assert "secret" not in repr(same)


def test_restore_refuses_occupied_databases_and_damaged_files(
    store, fake_dump, monkeypatch
) -> None:
    point = service(store).run(PostgresBackupConfig(backup_set="mine"))
    restorer = RestoreService(
        store, targets=lambda names: resolve_targets(names, configuration(), "")
    )
    statements: list[str] = []
    monkeypatch.setattr(
        restorer, "_execute", lambda target, statement, name: statements.append(statement)
    )
    monkeypatch.setattr(restore_service, "run_postgres_tool", lambda *_: "")

    monkeypatch.setattr(restorer, "_has_tables", lambda target: True)
    with pytest.raises(BackupError, match="--replace"):
        restorer.restore(point.backup_id)

    monkeypatch.setattr(restorer, "_has_tables", lambda target: False)
    store.put(f"{point.backup_id}/prefect.dump", b"corrupted")
    with pytest.raises(BackupError, match="checksum"):
        restorer.restore(point.backup_id)
    assert sum("CREATE" in statement for statement in statements) == 1
    assert sum("DROP" in statement for statement in statements) == 1


def test_target_environment_carries_the_password_outside_arguments() -> None:
    target = DatabaseTarget("a", "h", 1, "d", "u", "pw")
    assert target.environment("other")["PGPASSWORD"] == "pw"
    assert target.environment("other")["PGDATABASE"] == "other"
