"""Backup files on whichever storage backend DuckBricks is configured to use."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import obstore
from obstore.store import AzureStore, LocalStore, S3Store

from app.config import RuntimeConfiguration

MANIFEST_NAME = "manifest.json"
_STAMP_FORMAT = "%Y%m%dT%H%M%SZ"
_RUN_PATTERN = re.compile(r"^(?P<set>[a-z0-9][a-z0-9-]*)/(?P<stamp>\d{8}T\d{6}Z)/(?P<file>[^/]+)$")


@dataclass(frozen=True, slots=True)
class RestorePoint:
    """One stored backup run. Only runs with a manifest are complete."""

    backup_set: str
    created_at: datetime
    size_bytes: int
    files: tuple[str, ...]

    @property
    def backup_id(self) -> str:
        return f"{self.backup_set}/{self.created_at.strftime(_STAMP_FORMAT)}"

    @property
    def is_complete(self) -> bool:
        return MANIFEST_NAME in self.files

    @property
    def databases(self) -> tuple[str, ...]:
        return tuple(Path(name).stem for name in self.files if name.endswith(".dump"))


def backup_location(data_path: str) -> str:
    """Return the backup folder that belongs to a DuckLake data path.

    It sits beside the data folder, never inside it, because DuckLake's orphan cleanup scans
    everything below the data path. A bucket-root data path leaves no sibling, so only there
    the folder is nested; dumps are not Parquet files and are ignored by that scan.
    """
    trimmed = data_path.rstrip("/")
    parsed = urlparse(data_path)
    if parsed.scheme and not parsed.path.strip("/"):
        return f"{trimmed}/duckbricks-backups"
    return f"{trimmed}-backups"


class BackupStore:
    """Writes, lists, and deletes backup runs under a single root folder."""

    def __init__(self, store: Any, location: str) -> None:
        self._store = store
        self.location = location

    @classmethod
    def from_configuration(cls, configuration: RuntimeConfiguration | None = None) -> BackupStore:
        config = configuration or RuntimeConfiguration.current()
        location = backup_location(config.data_path)
        return cls(_build_store(config, location), location)

    def put(self, path: str, content: bytes | Path) -> None:
        obstore.put(self._store, path, content)

    def read(self, path: str) -> bytes:
        return bytes(obstore.get(self._store, path).bytes())

    def download(self, path: str, destination: Path) -> None:
        with destination.open("wb") as handle:
            for chunk in obstore.get(self._store, path).stream():
                handle.write(chunk)

    def list_runs(self, backup_set: str | None = None) -> list[RestorePoint]:
        """Return complete and incomplete runs, newest first."""
        prefix = f"{backup_set}/" if backup_set else None
        grouped: dict[tuple[str, str], list[tuple[str, int]]] = defaultdict(list)
        for batch in obstore.list(self._store, prefix=prefix):
            for item in batch:
                match = _RUN_PATTERN.match(item["path"])
                if match:
                    grouped[match["set"], match["stamp"]].append((match["file"], item["size"]))
        runs = [
            RestorePoint(
                backup_set=set_name,
                created_at=datetime.strptime(stamp, _STAMP_FORMAT).replace(tzinfo=UTC),
                size_bytes=sum(size for _, size in files),
                files=tuple(sorted(name for name, _ in files)),
            )
            for (set_name, stamp), files in grouped.items()
        ]
        return sorted(runs, key=lambda run: run.created_at, reverse=True)

    def list_restore_points(self, backup_set: str | None = None) -> list[RestorePoint]:
        return [run for run in self.list_runs(backup_set) if run.is_complete]

    def delete_run(self, run: RestorePoint) -> None:
        """Delete a run, manifest first so a partial delete never looks restorable."""
        ordered = sorted(run.files, key=lambda name: name != MANIFEST_NAME)
        for name in ordered:
            obstore.delete(self._store, f"{run.backup_id}/{name}")


def _build_store(config: RuntimeConfiguration, location: str) -> Any:
    backend = config.storage_backend.lower()
    if backend == "local":
        return LocalStore(prefix=location, mkdir=True)

    parsed = urlparse(location)
    prefix = parsed.path.strip("/")
    if backend == "azure":
        return _azure_store(config, parsed.netloc, prefix)

    options: dict[str, Any] = {
        "access_key_id": config.aws_access_key_id,
        "secret_access_key": config.aws_secret_access_key,
    }
    if backend == "s3":
        options["region"] = config.aws_region
    elif backend == "r2":
        options["endpoint"] = f"https://{config.r2_account_id}.r2.cloudflarestorage.com"
        options["region"] = "auto"
    elif backend == "minio":
        options["endpoint"] = config.minio_endpoint.rstrip("/")
        options["region"] = config.aws_region
        options["client_options"] = {"allow_http": config.minio_endpoint.startswith("http://")}
    elif backend == "gcs":
        # DuckBricks uses GCS HMAC keys, which only work through the S3-compatible endpoint.
        options = {
            "access_key_id": config.gcs_key_id,
            "secret_access_key": config.gcs_secret,
            "endpoint": "https://storage.googleapis.com",
            "region": "auto",
        }
    else:
        raise ValueError(f"Backups do not support the '{backend}' storage backend.")
    return S3Store(parsed.netloc, prefix=prefix, **options)


def _azure_store(config: RuntimeConfiguration, container: str, prefix: str) -> Any:
    account, key = config.azure_account, config.azure_key
    if config.azure_connection_string:
        parts = dict(
            part.split("=", maxsplit=1)
            for part in config.azure_connection_string.split(";")
            if "=" in part
        )
        account, key = parts.get("AccountName", ""), parts.get("AccountKey", "")
    if not account or not key:
        raise ValueError("Azure backups require an account name and account key.")
    return AzureStore(container, prefix=prefix, account_name=account, account_key=key)
