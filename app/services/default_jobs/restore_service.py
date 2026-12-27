"""Restores a stored PostgreSQL backup without destroying the current databases."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT

from app.services.default_jobs.backup_service import BackupError, run_postgres_tool, sha256_of
from app.services.default_jobs.backup_store import MANIFEST_NAME, BackupStore
from app.services.default_jobs.databases import DatabaseTarget, resolve_targets


class RestoreService:
    """Loads every dump into a staging database, then swaps them all into place by renaming."""

    def __init__(
        self,
        store: BackupStore,
        *,
        targets: Callable[[Sequence[str]], list[DatabaseTarget]] = resolve_targets,
    ) -> None:
        self._store = store
        self._targets = targets

    def restore(self, backup_id: str, *, replace: bool = False) -> None:
        manifest = json.loads(self._store.read(f"{backup_id}/{MANIFEST_NAME}"))
        entries = {entry["name"]: entry for entry in manifest["databases"]}
        selected = [name for name in ("duckbricks", "prefect") if name in entries]
        targets = {target.name: target for target in self._targets(selected)}
        if set(targets) != set(entries):
            raise BackupError(
                f"This backup holds {', '.join(sorted(entries))}, but this installation is "
                f"configured for {', '.join(sorted(targets))}. Check the "
                "database settings in .env."
            )

        occupied = [target.database for target in targets.values() if self._has_tables(target)]
        if occupied and not replace:
            raise BackupError(
                f"These databases already hold data: {', '.join(occupied)}. Stop the other "
                "services and add --replace to restore anyway; the current ones are renamed."
            )

        suffix = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        staged: list[tuple[DatabaseTarget, str]] = []
        try:
            with tempfile.TemporaryDirectory(prefix="duckbricks-restore-") as directory:
                for name, target in targets.items():
                    staging = f"{target.database}_restore_{suffix}"
                    dump = self._download(backup_id, entries[name], Path(directory))
                    self._execute(target, "CREATE DATABASE {} TEMPLATE template0", staging)
                    staged.append((target, staging))
                    print(f"Restoring '{target.database}'.")
                    run_postgres_tool(
                        [
                            "pg_restore",
                            "--no-owner",
                            "--exit-on-error",
                            "--single-transaction",
                            f"--dbname={staging}",
                            str(dump),
                        ],
                        target.environment(staging),
                    )
        except Exception:
            for target, staging in staged:
                self._execute(target, "DROP DATABASE IF EXISTS {} WITH (FORCE)", staging)
            raise

        for target, staging in staged:
            self._swap(target, staging, f"{target.database}_before_restore_{suffix}")
        if "prefect" in targets:
            print(
                "Prefect will show the run that created this backup as still running. "
                "You can cancel it in Prefect."
            )
        print("Restore complete. Start DuckBricks with: docker compose up -d --wait")

    def _download(self, backup_id: str, entry: dict[str, Any], directory: Path) -> Path:
        dump = directory / f"{entry['name']}.dump"
        self._store.download(f"{backup_id}/{entry['name']}.dump", dump)
        if sha256_of(dump) != entry["sha256"]:
            raise BackupError(f"{dump.name} is damaged: its checksum does not match.")
        return dump

    def _swap(self, target: DatabaseTarget, staging: str, previous: str) -> None:
        """Rename the staged database into place, keeping the current one if it has data."""
        keep = self._has_tables(target)
        with self._connect(target, "postgres") as cursor:
            cursor.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (target.database,),
            )
            rename = "ALTER DATABASE {} RENAME TO {}"
            current_name = sql.Identifier(target.database)
            previous_name = sql.Identifier(previous)
            cursor.execute(sql.SQL(rename).format(current_name, previous_name))
            try:
                cursor.execute(sql.SQL(rename).format(sql.Identifier(staging), current_name))
            except Exception:
                cursor.execute(sql.SQL(rename).format(previous_name, current_name))
                raise
            if keep:
                print(f"The previous '{target.database}' was kept as '{previous}'.")
            else:
                cursor.execute(sql.SQL("DROP DATABASE {}").format(previous_name))

    def _has_tables(self, target: DatabaseTarget) -> bool:
        with self._connect(target, target.database) as cursor:
            cursor.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_tables "
                "WHERE schemaname NOT IN ('pg_catalog', 'information_schema'))"
            )
            return bool(cursor.fetchone()[0])

    def _execute(self, target: DatabaseTarget, statement: str, database: str) -> None:
        with self._connect(target, "postgres") as cursor:
            cursor.execute(sql.SQL(statement).format(sql.Identifier(database)))

    @staticmethod
    @contextmanager
    def _connect(target: DatabaseTarget, database: str) -> Iterator[Any]:
        connection = psycopg2.connect(
            host=target.host,
            port=target.port,
            user=target.user,
            password=target.password,
            dbname=database,
        )
        connection.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
        try:
            with connection.cursor() as cursor:
                yield cursor
        finally:
            connection.close()
