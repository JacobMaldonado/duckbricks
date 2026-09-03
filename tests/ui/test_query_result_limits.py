"""Tests for Query page result-limit presentation and execution helpers."""

from unittest.mock import MagicMock

import pytest

from app.services.query import QueryEngine
from app.ui.components.results_grid import (
    ResultExport,
    _build_column_definitions,
    _clipboard_script,
    _format_execution_time,
    _result_summary,
    _row_summary,
    _truncation_message,
)
from app.ui.pages.query import _execute_query_for_display


def test_row_summary_describes_rows_as_shown() -> None:
    assert _row_summary(1) == "1 row shown"
    assert _row_summary(1_000) == "1,000 rows shown"


def test_result_summary_includes_execution_time_when_available() -> None:
    assert _result_summary(1_000, 0.237) == "1,000 rows shown · Execution time 237 ms"
    assert _result_summary(1, 1.234) == "1 row shown · Execution time 1.23 s"
    assert _result_summary(0, None) == "0 rows shown"


def test_execution_time_formatter_handles_very_fast_queries() -> None:
    assert _format_execution_time(0.0004) == "<1 ms"


def test_row_limit_truncation_message() -> None:
    message = _truncation_message(
        {
            "truncated": True,
            "truncation_reason": "row_limit",
            "row_count": 1_000,
            "row_limit": 1_000,
        }
    )

    assert message == "Showing the first 1,000 rows. The display limit is 1,000 rows."


def test_size_limit_truncation_message() -> None:
    message = _truncation_message(
        {
            "truncated": True,
            "truncation_reason": "size_limit",
            "row_count": 25,
            "result_size_limit_bytes": 32 * 1024 * 1024,
        }
    )

    assert message == "Showing 25 rows. The browser result reached the 32 MiB limit."


def test_non_truncated_result_has_no_warning() -> None:
    assert _truncation_message({"truncated": False}) is None


def test_result_export_serializes_only_data_columns() -> None:
    result_export = ResultExport(
        columns=[
            {"name": "city", "type": "VARCHAR"},
            {"name": "amount", "type": "DECIMAL(10,2)"},
        ],
        display_rows=[
            {"city": 'M\u00e9xico, "Centro"', "amount": "12.50"},
            {"city": "Monterrey", "amount": "8.00"},
        ],
    )

    assert result_export.as_csv_bytes().decode("utf-8-sig") == (
        'city,amount\r\n"M\u00e9xico, ""Centro""",12.50\r\nMonterrey,8.00\r\n'
    )
    assert result_export.as_clipboard_text() == (
        'city\tamount\r\n"M\u00e9xico, ""Centro"""\t12.50\r\nMonterrey\t8.00\r\n'
    )


def test_result_columns_include_full_name_and_type_tooltips() -> None:
    definitions = _build_column_definitions(
        [{"name": "a_very_long_column_name", "type": "TIMESTAMP WITH TIME ZONE"}]
    )

    assert definitions[0]["headerName"] == "#"
    assert "headerTooltip" not in definitions[0]
    assert definitions[1]["headerName"] == "a_very_long_column_name (TIMESTAMP WITH TIME ZONE)"
    assert definitions[1]["headerTooltip"] == definitions[1]["headerName"]


def test_clipboard_script_serializes_special_characters_safely() -> None:
    script = _clipboard_script("line 1\n'quoted' \\ path")

    assert "const text = \"line 1\\n'quoted' \\\\ path\";" in script
    assert "navigator.clipboard.writeText(text)" in script
    assert "document.execCommand('copy')" in script


@pytest.mark.asyncio
async def test_query_page_runs_selected_limit_through_io_worker(monkeypatch) -> None:
    engine = MagicMock(spec=QueryEngine)
    expected = {"success": True, "row_count": 500}
    engine.execute_for_display.return_value = expected
    io_worker_used = False

    async def fake_io_bound(callback, *args):
        nonlocal io_worker_used
        io_worker_used = True
        return callback(*args)

    monkeypatch.setattr("app.ui.pages.query.run.io_bound", fake_io_bound)

    result = await _execute_query_for_display(engine, "SELECT * FROM example", 500)

    assert io_worker_used is True
    assert result is expected
    engine.execute_for_display.assert_called_once_with("SELECT * FROM example", 500)
