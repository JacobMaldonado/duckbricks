"""Reusable AG Grid results renderer for SQL query output."""

import csv
import io
import json

from nicegui import ui


class ResultExport:
    """Serialize the displayed result window for download or clipboard use."""

    def __init__(self, columns: list[dict], display_rows: list[dict]):
        self._column_names = [str(column["name"]) for column in columns]
        self._display_rows = display_rows

    def as_csv_bytes(self) -> bytes:
        """Return an Excel-friendly UTF-8 CSV payload."""
        return self._serialize(delimiter=",").encode("utf-8-sig")

    def as_clipboard_text(self) -> str:
        """Return tab-separated text suitable for pasting into a spreadsheet."""
        return self._serialize(delimiter="\t")

    def _serialize(self, *, delimiter: str) -> str:
        output = io.StringIO(newline="")
        writer = csv.writer(output, delimiter=delimiter, lineterminator="\r\n")
        writer.writerow(self._column_names)
        for row in self._display_rows:
            writer.writerow([row.get(column_name, "") for column_name in self._column_names])
        return output.getvalue()


class ResultsGrid:
    """Renders SQL query results into an AG Grid."""

    def render(
        self,
        container: ui.element,
        result: dict,
        auto_height: bool = False,
        show_export_actions: bool = False,
    ) -> None:
        """Clear container and render result dict from QueryEngine.execute_typed()."""
        container.clear()
        with container:
            if not result.get("success"):
                with ui.card().classes("w-full bg-red-1 q-pa-md"):
                    ui.label("❌ Query Error").classes("text-h6 text-negative")
                    ui.label(result.get("error", "Unknown error")).classes(
                        "font-mono text-negative"
                    )
                return

            if result.get("message"):
                ui.label(f"✅ {result['message']}").classes("text-positive q-pa-sm")
                return

            columns = result.get("columns", [])
            if not columns:
                ui.label("✅ Query executed (no results).").classes("text-positive q-pa-sm")
                return

            display_rows = result.get("display_rows")
            if display_rows is None:
                rows = result.get("rows", [])
                column_names = [column["name"] for column in columns]
                display_rows = [
                    {
                        name: "" if value is None else str(value)
                        for name, value in zip(column_names, row)
                    }
                    for row in rows
                ]

            with ui.row().classes("w-full items-center justify-between q-px-xs q-py-none"):
                ui.label(
                    _result_summary(
                        result.get("row_count", len(display_rows)),
                        result.get("execution_time_seconds"),
                    )
                ).classes("text-caption text-grey")
                if show_export_actions:
                    self._render_export_menu(ResultExport(columns, display_rows))

            truncation_message = _truncation_message(result)
            if truncation_message:
                with ui.row().classes(
                    "w-full items-center gap-2 bg-orange-1 text-orange-10 q-pa-sm"
                ):
                    ui.icon("warning", size="20px")
                    ui.label(truncation_message).classes("text-body2")

            col_defs = _build_column_definitions(columns)
            dom_layout = "autoHeight" if auto_height else "normal"
            many_columns = len(columns) > 5
            grid_style = "width: 100%; overflow-x: auto;" if many_columns else "width: 100%;"
            if not auto_height:
                grid_style += " height: 100%;"
            (
                ui.aggrid(
                    options={
                        "columnDefs": col_defs,
                        "rowData": display_rows,
                        "domLayout": dom_layout,
                        "defaultColDef": {"sortable": True, "resizable": True, "minWidth": 120},
                        "suppressColumnVirtualisation": False,
                        "rowBuffer": 20,
                        "tooltipShowDelay": 250,
                    },
                )
                .classes("w-full")
                .style(grid_style)
            )

    def _render_export_menu(self, result_export: ResultExport) -> None:
        async def copy_to_clipboard() -> None:
            copied = await ui.run_javascript(
                _clipboard_script(result_export.as_clipboard_text()),
                timeout=10,
            )
            if copied:
                ui.notify("Displayed rows copied to the clipboard.", type="positive")
            else:
                ui.notify("The browser could not access the clipboard.", type="warning")

        with (
            ui.dropdown_button(
                "Export",
                icon="download",
                color=None,
                auto_close=True,
            )
            .props("flat dense no-caps")
            .classes("text-grey-7")
            .tooltip("Export the rows currently shown")
        ):
            ui.item(
                "Download CSV",
                on_click=lambda: ui.download(
                    result_export.as_csv_bytes(),
                    filename="duckbricks-query-results.csv",
                    media_type="text/csv; charset=utf-8",
                ),
            )
            ui.item("Copy to clipboard", on_click=copy_to_clipboard)


def _build_column_definitions(columns: list[dict]) -> list[dict]:
    row_number_column = {
        "headerName": "#",
        "valueGetter": "node.rowIndex + 1",
        "width": 60,
        "minWidth": 60,
        "maxWidth": 60,
        "pinned": "left",
        "sortable": False,
        "filter": False,
        "resizable": False,
        "suppressMovable": True,
        "cellStyle": {"color": "#9e9e9e", "textAlign": "right"},
    }
    data_columns = []
    for column in columns:
        column_name = str(column["name"])
        column_type = str(column["type"])
        full_label = f"{column_name} ({column_type})"
        data_columns.append(
            {
                "headerName": full_label,
                "headerTooltip": full_label,
                "field": column_name,
                "sortable": True,
                "resizable": True,
                "filter": True,
                "minWidth": 120,
            }
        )
    return [row_number_column, *data_columns]


def _clipboard_script(text: str) -> str:
    serialized_text = json.dumps(text)
    return f"""
        (async () => {{
            const text = {serialized_text};
            try {{
                if (window.isSecureContext && navigator.clipboard) {{
                    await navigator.clipboard.writeText(text);
                    return true;
                }}
                const textarea = document.createElement('textarea');
                textarea.value = text;
                textarea.style.position = 'fixed';
                textarea.style.opacity = '0';
                document.body.appendChild(textarea);
                textarea.focus();
                textarea.select();
                const copied = document.execCommand('copy');
                textarea.remove();
                return copied;
            }} catch (error) {{
                console.error('Could not copy query results', error);
                return false;
            }}
        }})()
    """


def _row_summary(row_count: int) -> str:
    noun = "row" if row_count == 1 else "rows"
    return f"{row_count:,} {noun} shown"


def _result_summary(row_count: int, execution_time_seconds: float | None) -> str:
    row_summary = _row_summary(row_count)
    if execution_time_seconds is None:
        return row_summary
    return f"{row_summary} · Execution time {_format_execution_time(execution_time_seconds)}"


def _format_execution_time(execution_time_seconds: float) -> str:
    duration = max(0.0, execution_time_seconds)
    if duration < 0.001:
        return "<1 ms"
    if duration < 1:
        return f"{duration * 1_000:.0f} ms"
    return f"{duration:.2f} s"


def _truncation_message(result: dict) -> str | None:
    if not result.get("truncated"):
        return None
    row_count = int(result.get("row_count", 0))
    if result.get("truncation_reason") == "size_limit":
        size_limit = int(result.get("result_size_limit_bytes", 0))
        size_label = _format_binary_size(size_limit)
        return f"Showing {row_count:,} rows. The browser result reached the {size_label} limit."
    row_limit = int(result.get("row_limit", row_count))
    return f"Showing the first {row_count:,} rows. The display limit is {row_limit:,} rows."


def _format_binary_size(size_bytes: int) -> str:
    mib = 1024 * 1024
    if size_bytes >= mib:
        return f"{size_bytes / mib:g} MiB"
    kib = 1024
    if size_bytes >= kib:
        return f"{size_bytes / kib:g} KiB"
    return f"{size_bytes} bytes"
