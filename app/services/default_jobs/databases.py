"""Resolves the PostgreSQL databases that make up a DuckBricks installation."""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy.engine import URL, make_url

from app.config import PREFECT_DATABASE_URL, RuntimeConfiguration


@dataclass(frozen=True, slots=True)
class DatabaseTarget:
    """Connection details for one database, passed to PostgreSQL tools by environment."""

    name: str
    host: str
    port: int
    database: str
    user: str
    password: str = field(repr=False)

    @classmethod
    def from_url(cls, name: str, url: URL) -> DatabaseTarget:
        return cls(
            name=name,
            host=url.host or "localhost",
            port=url.port or 5432,
            database=url.database or name,
            user=url.username or "",
            password=url.password or "",
        )

    @property
    def location(self) -> tuple[str, int, str]:
        return self.host, self.port, self.database

    def environment(self, database: str | None = None) -> dict[str, str]:
        """Return libpq variables, which keep the password out of process arguments."""
        return {
            **os.environ,
            "PGHOST": self.host,
            "PGPORT": str(self.port),
            "PGDATABASE": database or self.database,
            "PGUSER": self.user,
            "PGPASSWORD": self.password,
        }


def resolve_targets(
    names: Iterable[str],
    configuration: RuntimeConfiguration | None = None,
    prefect_database_url: str = PREFECT_DATABASE_URL,
) -> list[DatabaseTarget]:
    """Expand selected database names into the physical databases to dump.

    ``duckbricks`` covers application state and the DuckLake catalog. They normally share one
    database, but are configured separately, so a distinct catalog is added when needed.
    """
    config = configuration or RuntimeConfiguration.current()
    application_url = make_url(config.database_url)
    targets: list[DatabaseTarget] = []
    for name in names:
        if name == "duckbricks":
            application = DatabaseTarget.from_url("duckbricks", application_url)
            catalog = DatabaseTarget(
                name="catalog",
                host=config.ducklake_pg_host,
                port=config.ducklake_pg_port,
                database=config.ducklake_pg_database,
                user=config.ducklake_pg_user,
                password=config.ducklake_pg_password,
            )
            targets.append(application)
            if catalog.location != application.location:
                targets.append(catalog)
        elif name == "prefect":
            url = (
                make_url(prefect_database_url)
                if prefect_database_url
                else application_url.set(database="prefect")
            )
            targets.append(DatabaseTarget.from_url("prefect", url))
        else:
            raise ValueError(f"Unknown database '{name}'.")
    return targets
