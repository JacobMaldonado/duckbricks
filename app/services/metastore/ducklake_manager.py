"""DuckDB + DuckLake connection manager."""

import json
import threading

import duckdb
from duckbricks_utils.storage.factory import StorageBackendFactory

from app.config import (
    DUCKLAKE_NAME,
    DUCKLAKE_PG_DATABASE,
    DUCKLAKE_PG_HOST,
    DUCKLAKE_PG_PASSWORD,
    DUCKLAKE_PG_PORT,
    DUCKLAKE_PG_USER,
    STORAGE_BACKEND,
)


class MetastoreManager:
    """Manages the DuckDB connection with DuckLake metastore."""

    def __init__(self):
        self._lock = threading.Lock()
        self._conn: duckdb.DuckDBPyConnection | None = None
        self._initialized = False

    def _build_catalog_connection_string(self) -> str:
        return (
            f"host={DUCKLAKE_PG_HOST} "
            f"port={DUCKLAKE_PG_PORT} "
            f"dbname={DUCKLAKE_PG_DATABASE} "
            f"user={DUCKLAKE_PG_USER} "
            f"password={DUCKLAKE_PG_PASSWORD}"
        )

    def initialize(self) -> dict:
        """Initialize the DuckLake metastore backed by PostgreSQL."""
        with self._lock:
            if self._conn is not None:
                self._conn.close()

            backend = StorageBackendFactory.from_env()
            storage_path = backend.data_path()

            self._conn = duckdb.connect()
            backend.configure(self._conn)
            self._conn.execute("INSTALL ducklake; LOAD ducklake;")
            self._conn.execute("INSTALL postgres; LOAD postgres;")

            catalog_dsn = self._build_catalog_connection_string()
            self._conn.execute(
                f"ATTACH 'ducklake:postgres:{catalog_dsn}' AS {DUCKLAKE_NAME} "
                f"(DATA_PATH '{storage_path}', AUTOMATIC_MIGRATION TRUE)"
            )
            self._conn.execute(f"USE {DUCKLAKE_NAME}")
            self._initialized = True
            return self.status()

    def status(self) -> dict:
        """Return metastore status."""
        backend = StorageBackendFactory.from_env()
        return {
            "initialized": self._initialized,
            "catalog_backend": "postgresql",
            "catalog_host": DUCKLAKE_PG_HOST,
            "catalog_database": DUCKLAKE_PG_DATABASE,
            "storage_backend": STORAGE_BACKEND,
            "data_path": backend.data_path(),
            "ducklake_name": DUCKLAKE_NAME,
        }

    @property
    def is_initialized(self) -> bool:
        return self._initialized

    def check_connectivity(self) -> bool:
        """Return whether the initialized DuckDB connection can execute a probe query."""
        if not self._initialized or self._conn is None:
            return False
        with self._lock:
            try:
                row = self._conn.execute("SELECT 1").fetchone()
                return bool(row and row[0] == 1)
            except Exception:
                return False

    def execute_query(self, sql: str) -> dict:
        """Execute a SQL query and return results."""
        if not self._initialized:
            raise RuntimeError("Metastore not initialized. Call POST /api/metastore/init first.")

        with self._lock:
            try:
                result = self._conn.execute(sql)
                description = result.description
                if description:
                    columns = [col[0] for col in description]
                    rows = result.fetchall()
                    return {
                        "success": True,
                        "columns": columns,
                        "rows": [list(row) for row in rows],
                        "row_count": len(rows),
                    }
                else:
                    return {
                        "success": True,
                        "columns": [],
                        "rows": [],
                        "row_count": 0,
                        "message": "Query executed successfully (no results).",
                    }
            except Exception as e:
                return {
                    "success": False,
                    "error": str(e),
                }

    def list_tables(self) -> list[dict]:
        """List all tables in the DuckLake metastore."""
        if not self._initialized:
            raise RuntimeError("Metastore not initialized.")

        with self._lock:
            tables_result = self._conn.execute(
                f"SELECT table_name FROM information_schema.tables "
                f"WHERE table_catalog = '{DUCKLAKE_NAME}' AND table_schema = 'main'"
            ).fetchall()

            tables = []
            for (table_name,) in tables_result:
                col_info = self._conn.execute(
                    f"SELECT column_name, data_type FROM information_schema.columns "
                    f"WHERE table_catalog = '{DUCKLAKE_NAME}' AND table_schema = 'main' "
                    f"AND table_name = '{table_name}'"
                ).fetchall()

                try:
                    count_result = self._conn.execute(
                        f'SELECT COUNT(*) FROM {DUCKLAKE_NAME}.main."{table_name}"'
                    ).fetchone()
                    row_count = count_result[0] if count_result else 0
                except Exception:
                    row_count = -1

                tables.append(
                    {
                        "name": table_name,
                        "column_count": len(col_info),
                        "row_count": row_count,
                        "columns": [
                            {"column_name": col[0], "data_type": col[1]} for col in col_info
                        ],
                    }
                )

            return tables

    def list_catalogs(self) -> list[str]:
        """List all user-facing database catalogs (excluding system databases)."""
        if not self._initialized:
            raise RuntimeError("Metastore not initialized.")

        with self._lock:
            result = self._conn.execute("SHOW DATABASES").fetchall()
            excluded = {"memory", "system", "temp"}
            return [
                row[0]
                for row in result
                if row[0] not in excluded and not row[0].startswith("__ducklake_metadata_")
            ]

    def list_schemas(self, catalog: str) -> list[str]:
        """List schemas within a catalog."""
        if not self._initialized:
            raise RuntimeError("Metastore not initialized.")

        with self._lock:
            result = self._conn.execute(
                f"SELECT schema_name FROM information_schema.schemata "
                f"WHERE catalog_name = '{catalog}'"
            ).fetchall()
            return [row[0] for row in result]

    def list_tables_in_schema(self, catalog: str, schema: str) -> list[str]:
        """List table names in a specific catalog.schema."""
        if not self._initialized:
            raise RuntimeError("Metastore not initialized.")

        with self._lock:
            result = self._conn.execute(
                f"SELECT table_name FROM information_schema.tables "
                f"WHERE table_catalog = '{catalog}' "
                f"AND table_schema = '{schema}'"
            ).fetchall()
            return [row[0] for row in result]

    def execute_query_typed(self, sql: str) -> dict:
        """Execute a SQL query and return results with column type info."""
        if not self._initialized:
            raise RuntimeError("Metastore not initialized.")

        with self._lock:
            try:
                result = self._conn.execute(sql)
                description = result.description
                if description:
                    columns = [{"name": desc[0], "type": str(desc[1])} for desc in description]
                    rows = result.fetchall()
                    return {
                        "success": True,
                        "columns": columns,
                        "rows": [list(row) for row in rows],
                        "row_count": len(rows),
                    }
                else:
                    return {
                        "success": True,
                        "columns": [],
                        "rows": [],
                        "row_count": 0,
                        "message": "Query executed successfully (no results).",
                    }
            except Exception as e:
                return {
                    "success": False,
                    "columns": [],
                    "rows": [],
                    "row_count": 0,
                    "error": str(e),
                }

    def execute_query_window(
        self,
        sql: str,
        *,
        row_limit: int,
        result_size_limit_bytes: int,
    ) -> dict:
        """Execute SQL and incrementally collect a browser-safe result window."""
        if not self._initialized:
            raise RuntimeError("Metastore not initialized.")
        if row_limit < 1:
            raise ValueError("row_limit must be at least 1")
        if result_size_limit_bytes < 2:
            raise ValueError("result_size_limit_bytes must be at least 2")

        result_metadata = {
            "truncated": False,
            "truncation_reason": None,
            "result_size_bytes": 2,
            "row_limit": row_limit,
            "result_size_limit_bytes": result_size_limit_bytes,
        }

        with self._lock:
            try:
                result = self._conn.execute(sql)
                description = result.description
                if not description:
                    return {
                        "success": True,
                        "columns": [],
                        "display_rows": [],
                        "row_count": 0,
                        "message": "Query executed successfully (no results).",
                        **result_metadata,
                    }

                columns = [{"name": desc[0], "type": str(desc[1])} for desc in description]
                column_names = [column["name"] for column in columns]
                display_rows: list[dict[str, str]] = []
                result_size_bytes = 2
                truncation_reason: str | None = None

                while True:
                    row = result.fetchone()
                    if row is None:
                        break
                    if len(display_rows) >= row_limit:
                        truncation_reason = "row_limit"
                        break

                    display_row = {
                        name: "" if value is None else str(value)
                        for name, value in zip(column_names, row)
                    }
                    encoded_row = json.dumps(
                        display_row,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ).encode("utf-8")
                    separator_bytes = 1 if display_rows else 0
                    candidate_size = result_size_bytes + separator_bytes + len(encoded_row)
                    if candidate_size > result_size_limit_bytes:
                        truncation_reason = "size_limit"
                        break

                    display_rows.append(display_row)
                    result_size_bytes = candidate_size

                return {
                    "success": True,
                    "columns": columns,
                    "display_rows": display_rows,
                    "row_count": len(display_rows),
                    "truncated": truncation_reason is not None,
                    "truncation_reason": truncation_reason,
                    "result_size_bytes": result_size_bytes,
                    "row_limit": row_limit,
                    "result_size_limit_bytes": result_size_limit_bytes,
                }
            except Exception as e:
                return {
                    "success": False,
                    "columns": [],
                    "display_rows": [],
                    "row_count": 0,
                    "error": str(e),
                    **result_metadata,
                }

    def get_table(self, table_name: str) -> dict | None:
        """Get detailed info for a specific table."""
        if not self._initialized:
            raise RuntimeError("Metastore not initialized.")

        with self._lock:
            exists = self._conn.execute(
                f"SELECT table_name FROM information_schema.tables "
                f"WHERE table_catalog = '{DUCKLAKE_NAME}' AND table_schema = 'main' "
                f"AND table_name = '{table_name}'"
            ).fetchone()

            if not exists:
                return None

            col_info = self._conn.execute(
                f"SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                f"WHERE table_catalog = '{DUCKLAKE_NAME}' AND table_schema = 'main' "
                f"AND table_name = '{table_name}' ORDER BY ordinal_position"
            ).fetchall()

            try:
                count_result = self._conn.execute(
                    f'SELECT COUNT(*) FROM {DUCKLAKE_NAME}.main."{table_name}"'
                ).fetchone()
                row_count = count_result[0] if count_result else 0
            except Exception:
                row_count = -1

            return {
                "name": table_name,
                "column_count": len(col_info),
                "row_count": row_count,
                "columns": [
                    {
                        "column_name": col[0],
                        "data_type": col[1],
                        "is_nullable": col[2],
                    }
                    for col in col_info
                ],
            }

    def get_table_comment(self, catalog: str, schema: str, table: str) -> str | None:
        """Return the comment/description for a table, or None if not set."""
        with self._lock:
            try:
                result = self._conn.execute(
                    "SELECT table_comment FROM information_schema.tables "
                    "WHERE table_catalog = ? AND table_schema = ? AND table_name = ?",
                    [catalog, schema, table],
                ).fetchone()
                return result[0] if result else None
            except Exception:
                return None

    def get_view_definition(self, catalog: str, schema: str, view: str) -> str | None:
        """Return the SQL definition for a view, or None if not a view."""
        with self._lock:
            try:
                result = self._conn.execute(
                    "SELECT view_definition FROM information_schema.views "
                    "WHERE table_catalog = ? AND table_schema = ? AND table_name = ?",
                    [catalog, schema, view],
                ).fetchone()
                return result[0] if result else None
            except Exception:
                return None

    def get_table_history(self, catalog: str, schema: str, table: str) -> list[dict]:
        """Return DuckLake snapshot history for a table."""
        with self._lock:
            try:
                identity = self._get_asset_identity(catalog, schema, table)
                if identity is None:
                    return []
                asset_id, _ = identity
                rows = self._conn.execute(
                    "SELECT snapshot_id, snapshot_time, entry.key AS operation, "
                    "author, commit_message "
                    "FROM ducklake_snapshots(?) AS snapshots, "
                    "UNNEST(map_entries(snapshots.changes)) AS item(entry) "
                    "WHERE list_contains(entry.value, ?) OR list_contains(entry.value, ?) "
                    "ORDER BY snapshot_id DESC",
                    [catalog, str(asset_id), f"{schema}.{table}"],
                ).fetchall()
                return [
                    {
                        "snapshot_id": row[0],
                        "snapshot_time": row[1],
                        "operation": row[2],
                        "author": row[3],
                        "commit_message": row[4],
                    }
                    for row in rows
                ]
            except Exception:
                return []

    def get_table_properties(self, catalog: str, schema: str, table: str) -> dict:
        """Return file-level properties: path, file count, total size."""
        with self._lock:
            props: dict = {
                "catalog": catalog,
                "schema": schema,
                "table": table,
                "catalog_backend": "postgresql",
                "catalog_host": DUCKLAKE_PG_HOST,
                "data_path": StorageBackendFactory.from_env().data_path(),
                "file_count": None,
                "total_size_bytes": None,
                "estimated_rows": None,
                "asset_uuid": None,
            }
            try:
                identity = self._get_asset_identity(catalog, schema, table)
                if identity is not None:
                    props["asset_uuid"] = identity[1]

                asset_type = self._get_asset_type(catalog, schema, table)
                if asset_type != "BASE TABLE":
                    return props

                size_row = self._conn.execute(
                    "SELECT estimated_size FROM duckdb_tables() "
                    "WHERE database_name = ? AND schema_name = ? AND table_name = ?",
                    [catalog, schema, table],
                ).fetchone()
                props["estimated_rows"] = size_row[0] if size_row else None

                rows = self._conn.execute(
                    "SELECT data_file, data_file_size_bytes "
                    "FROM ducklake_list_files(?, ?, schema => ?)",
                    [catalog, table, schema],
                ).fetchall()
                data_files = [row for row in rows if row[0] is not None]
                props["file_count"] = len(data_files)
                props["total_size_bytes"] = sum(row[1] for row in data_files if row[1] is not None)
            except Exception:
                pass
            return props

    def get_asset_type(self, catalog: str, schema: str, table: str) -> str | None:
        """Return BASE TABLE or VIEW for a catalog asset."""
        if not self._initialized:
            raise RuntimeError("Metastore not initialized.")
        with self._lock:
            return self._get_asset_type(catalog, schema, table)

    def _get_asset_type(self, catalog: str, schema: str, table: str) -> str | None:
        row = self._conn.execute(
            "SELECT table_type FROM information_schema.tables "
            "WHERE table_catalog = ? AND table_schema = ? AND table_name = ?",
            [catalog, schema, table],
        ).fetchone()
        return row[0] if row else None

    def _get_asset_identity(
        self,
        catalog: str,
        schema: str,
        asset_name: str,
    ) -> tuple[int, str | None] | None:
        metadata_catalog = f"__ducklake_metadata_{catalog}"
        metadata_schema_row = self._conn.execute(
            "SELECT table_schema FROM information_schema.tables "
            "WHERE table_catalog = ? AND table_name = 'ducklake_table' LIMIT 1",
            [metadata_catalog],
        ).fetchone()
        if metadata_schema_row is None:
            return None

        quoted_catalog = self._quote_identifier(metadata_catalog)
        quoted_schema = self._quote_identifier(metadata_schema_row[0])
        table_relation = f"{quoted_catalog}.{quoted_schema}.ducklake_table"
        view_relation = f"{quoted_catalog}.{quoted_schema}.ducklake_view"
        schema_relation = f"{quoted_catalog}.{quoted_schema}.ducklake_schema"
        row = self._conn.execute(
            "SELECT asset_id, CAST(asset_uuid AS VARCHAR) FROM ("
            f"SELECT item.table_id AS asset_id, item.table_uuid AS asset_uuid "
            f"FROM {table_relation} AS item "
            f"JOIN {schema_relation} AS namespace USING (schema_id) "
            "WHERE item.end_snapshot IS NULL AND namespace.end_snapshot IS NULL "
            "AND namespace.schema_name = ? AND item.table_name = ? "
            "UNION ALL "
            f"SELECT item.view_id AS asset_id, item.view_uuid AS asset_uuid "
            f"FROM {view_relation} AS item "
            f"JOIN {schema_relation} AS namespace USING (schema_id) "
            "WHERE item.end_snapshot IS NULL AND namespace.end_snapshot IS NULL "
            "AND namespace.schema_name = ? AND item.view_name = ?"
            ") AS identities LIMIT 1",
            [schema, asset_name, schema, asset_name],
        ).fetchone()
        return (row[0], row[1]) if row else None

    @staticmethod
    def _quote_identifier(identifier: str) -> str:
        return f'"{identifier.replace(chr(34), chr(34) * 2)}"'

    def list_tables_in_schema_with_types(self, catalog: str, schema: str) -> list[dict]:
        """Return list of dicts with name and table_type (BASE TABLE or VIEW)."""
        if not self._initialized:
            raise RuntimeError("Metastore not initialized.")
        with self._lock:
            result = self._conn.execute(
                "SELECT table_name, table_type FROM information_schema.tables "
                "WHERE table_catalog = ? AND table_schema = ?",
                [catalog, schema],
            ).fetchall()
            return [{"name": row[0], "table_type": row[1]} for row in result]

    def list_columns(self, catalog: str, schema: str, table: str) -> list[dict]:
        """Return live column definitions and comments for a table or view."""
        if not self._initialized:
            return []
        with self._lock:
            try:
                result = self._conn.execute(
                    "SELECT column_name, data_type, is_nullable, column_comment "
                    "FROM information_schema.columns "
                    "WHERE table_catalog = ? AND table_schema = ? AND table_name = ? "
                    "ORDER BY ordinal_position",
                    [catalog, schema, table],
                ).fetchall()
                return [
                    {
                        "name": row[0],
                        "type": row[1],
                        "nullable": row[2] == "YES",
                        "description": row[3],
                    }
                    for row in result
                ]
            except Exception:
                return []

    def search_tables(self, query: str) -> list[dict]:
        """Search tables and views by name across all catalogs."""
        with self._lock:
            try:
                rows = self._conn.execute(
                    "SELECT table_catalog, table_schema, table_name, table_type "
                    "FROM information_schema.tables "
                    "WHERE LOWER(table_name) LIKE LOWER(?)",
                    [f"%{query}%"],
                ).fetchall()
                return [
                    {
                        "catalog": row[0],
                        "schema": row[1],
                        "name": row[2],
                        "table_type": row[3],
                        "full_path": f"{row[0]}.{row[1]}.{row[2]}",
                    }
                    for row in rows
                ]
            except Exception:
                return []
