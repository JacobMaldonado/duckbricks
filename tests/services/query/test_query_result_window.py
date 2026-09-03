"""Tests for bounded interactive Query page results."""

import json
from collections.abc import Generator
from unittest.mock import MagicMock

import duckdb
import pytest

from app.services.metastore.ducklake_manager import MetastoreManager
from app.services.query.query_engine import (
    DEFAULT_QUERY_ROW_LIMIT,
    QUERY_RESULT_SIZE_LIMIT_BYTES,
    QUERY_ROW_LIMIT_OPTIONS,
    QueryEngine,
)


@pytest.fixture
def initialized_memory_manager() -> Generator[MetastoreManager, None, None]:
    manager = MetastoreManager()
    connection = duckdb.connect()
    manager._conn = connection
    manager._initialized = True
    try:
        yield manager
    finally:
        connection.close()


def test_result_window_stops_at_row_limit_with_sentinel(
    initialized_memory_manager: MetastoreManager,
) -> None:
    result = initialized_memory_manager.execute_query_window(
        "SELECT range AS value FROM range(1001)",
        row_limit=1_000,
        result_size_limit_bytes=QUERY_RESULT_SIZE_LIMIT_BYTES,
    )

    assert result["success"] is True
    assert result["row_count"] == 1_000
    assert len(result["display_rows"]) == 1_000
    assert result["truncated"] is True
    assert result["truncation_reason"] == "row_limit"


def test_result_window_does_not_mark_exact_limit_as_truncated(
    initialized_memory_manager: MetastoreManager,
) -> None:
    result = initialized_memory_manager.execute_query_window(
        "SELECT range AS value FROM range(1000)",
        row_limit=1_000,
        result_size_limit_bytes=QUERY_RESULT_SIZE_LIMIT_BYTES,
    )

    assert result["row_count"] == 1_000
    assert result["truncated"] is False
    assert result["truncation_reason"] is None


def test_result_window_counts_utf8_json_bytes(
    initialized_memory_manager: MetastoreManager,
) -> None:
    display_row = {"payload": "é" * 10}
    encoded_row_size = len(
        json.dumps(display_row, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    two_row_size = 2 + encoded_row_size + 1 + encoded_row_size

    result = initialized_memory_manager.execute_query_window(
        "SELECT repeat('é', 10) AS payload FROM range(3)",
        row_limit=10,
        result_size_limit_bytes=two_row_size,
    )

    assert result["row_count"] == 2
    assert result["result_size_bytes"] == two_row_size
    assert result["result_size_bytes"] <= result["result_size_limit_bytes"]
    assert result["truncated"] is True
    assert result["truncation_reason"] == "size_limit"


def test_result_window_omits_a_single_oversized_row(
    initialized_memory_manager: MetastoreManager,
) -> None:
    result = initialized_memory_manager.execute_query_window(
        "SELECT repeat('x', 100) AS payload",
        row_limit=10,
        result_size_limit_bytes=16,
    )

    assert result["row_count"] == 0
    assert result["display_rows"] == []
    assert result["result_size_bytes"] == 2
    assert result["truncated"] is True
    assert result["truncation_reason"] == "size_limit"


def test_result_window_handles_empty_results_and_ddl(
    initialized_memory_manager: MetastoreManager,
) -> None:
    empty_result = initialized_memory_manager.execute_query_window(
        "SELECT range AS value FROM range(0)",
        row_limit=100,
        result_size_limit_bytes=1_024,
    )
    ddl_result = initialized_memory_manager.execute_query_window(
        "CREATE TABLE result_window_test (value INTEGER)",
        row_limit=100,
        result_size_limit_bytes=1_024,
    )

    assert empty_result["success"] is True
    assert empty_result["display_rows"] == []
    assert empty_result["truncated"] is False
    assert ddl_result["success"] is True
    assert ddl_result["row_count"] == 0
    assert ddl_result["columns"][0]["name"] == "Count"


def test_result_window_preserves_query_errors(
    initialized_memory_manager: MetastoreManager,
) -> None:
    result = initialized_memory_manager.execute_query_window(
        "SELECT * FROM missing_result_window_table",
        row_limit=100,
        result_size_limit_bytes=1_024,
    )

    assert result["success"] is False
    assert result["display_rows"] == []
    assert result["truncated"] is False
    assert result["error"]


def test_existing_typed_execution_remains_unrestricted(
    initialized_memory_manager: MetastoreManager,
) -> None:
    result = initialized_memory_manager.execute_query_typed(
        "SELECT range AS value FROM range(1001)"
    )

    assert result["success"] is True
    assert result["row_count"] == 1_001
    assert len(result["rows"]) == 1_001


def test_query_engine_applies_limits_and_records_execution_time(monkeypatch) -> None:
    metastore = MagicMock(spec=MetastoreManager)
    expected = {"success": True, "row_count": 0}
    metastore.execute_query_window.return_value = expected
    engine = QueryEngine(metastore)
    clock = iter((10.0, 10.25))
    monkeypatch.setattr("app.services.query.query_engine.perf_counter", lambda: next(clock))

    result = engine.execute_for_display("SELECT 1", 5_000)

    assert result == {
        "success": True,
        "row_count": 0,
        "execution_time_seconds": 0.25,
    }
    metastore.execute_query_window.assert_called_once_with(
        "SELECT 1",
        row_limit=5_000,
        result_size_limit_bytes=QUERY_RESULT_SIZE_LIMIT_BYTES,
    )
    assert DEFAULT_QUERY_ROW_LIMIT == 1_000
    assert QUERY_ROW_LIMIT_OPTIONS == (100, 500, 1_000, 5_000, 10_000)


@pytest.mark.parametrize(
    ("row_limit", "size_limit", "message"),
    [(0, 1_024, "row_limit"), (100, 1, "result_size_limit_bytes")],
)
def test_result_window_rejects_invalid_limits(
    initialized_memory_manager: MetastoreManager,
    row_limit: int,
    size_limit: int,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        initialized_memory_manager.execute_query_window(
            "SELECT 1",
            row_limit=row_limit,
            result_size_limit_bytes=size_limit,
        )
