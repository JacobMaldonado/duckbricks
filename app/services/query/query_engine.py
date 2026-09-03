"""SQL query execution engine backed by a DuckDB connection."""

from time import perf_counter

from app.services.metastore.ducklake_manager import MetastoreManager

DEFAULT_QUERY_ROW_LIMIT = 1_000
QUERY_ROW_LIMIT_OPTIONS = (100, 500, 1_000, 5_000, 10_000)
QUERY_RESULT_SIZE_LIMIT_BYTES = 32 * 1024 * 1024


class QueryEngine:
    """Executes SQL queries against the DuckLake catalog."""

    def __init__(self, metastore: MetastoreManager) -> None:
        self._metastore = metastore

    def execute(self, sql: str) -> dict:
        """Execute SQL and return plain columns/rows result."""
        return self._metastore.execute_query(sql)

    def execute_typed(self, sql: str) -> dict:
        """Execute SQL and return typed column metadata with rows."""
        return self._metastore.execute_query_typed(sql)

    def execute_for_display(self, sql: str, row_limit: int = DEFAULT_QUERY_ROW_LIMIT) -> dict:
        """Execute SQL with the Query page's browser result safety limits."""
        started_at = perf_counter()
        result = self._metastore.execute_query_window(
            sql,
            row_limit=row_limit,
            result_size_limit_bytes=QUERY_RESULT_SIZE_LIMIT_BYTES,
        )
        return {
            **result,
            "execution_time_seconds": perf_counter() - started_at,
        }
