"""Stored backups of a PostgreSQL backup job."""

from __future__ import annotations

from nicegui import run, ui

from app.services.default_jobs.backup_store import BackupStore, RestorePoint

_DATABASE_LABELS = {"duckbricks": "DuckBricks", "catalog": "DuckLake catalog", "prefect": "Prefect"}


def format_size(size_bytes: int) -> str:
    size = size_bytes / 1024
    if size < 1024:
        return f"{size:.0f} KB"
    return f"{size / 1024:.1f} MB" if size < 1024**2 else f"{size / 1024**2:.1f} GB"


def restore_command(point: RestorePoint) -> str:
    return (
        "docker compose run --rm --no-deps duckbricks "
        f"python -m app.restore_backup {point.backup_id}"
    )


class RestorePointsCard:
    """Lists a job's backups and explains how to restore each one."""

    def __init__(self, backup_set: str) -> None:
        self._backup_set = backup_set
        self._rows: ui.column | None = None
        self._caption: ui.label | None = None

    def render(self) -> None:
        with ui.card().classes("w-full q-pa-none gap-0"):
            with ui.row().classes("w-full items-center q-pa-md no-wrap"):
                with ui.column().classes("gap-0 min-w-0"):
                    ui.label("Restore points").classes("text-h6 text-weight-medium")
                    self._caption = (
                        ui.label("Loading from storage…")
                        .classes("text-caption text-grey-7")
                        .style("overflow-wrap: anywhere")
                    )
                ui.space()
                ui.button(icon="refresh", on_click=self._load).props(
                    "flat round color=grey-7 aria-label='Refresh restore points'"
                )
            self._rows = ui.column().classes("w-full gap-0")
        ui.timer(0.05, self._load, once=True)

    async def _load(self) -> None:
        if not self._rows or not self._caption:
            return
        try:
            location, points = await run.io_bound(self._fetch)
        except Exception as exc:
            self._caption.set_text("Backup storage is unavailable.")
            self._show_message("cloud_off", str(exc))
            return
        total = format_size(sum(point.size_bytes for point in points))
        self._caption.set_text(
            f"{len(points)} backup(s), {total} in {location}/{self._backup_set}/"
            if points
            else f"Backups are stored in {location}/{self._backup_set}/"
        )
        if not points:
            self._show_message("inventory_2", "No backups yet. Press Run now to create one.")
            return
        self._rows.clear()
        with self._rows:
            for point in points:
                self._render_point(point)

    def _fetch(self) -> tuple[str, list[RestorePoint]]:
        store = BackupStore.from_configuration()
        return store.location, store.list_restore_points(self._backup_set)

    def _render_point(self, point: RestorePoint) -> None:
        with (
            ui.row()
            .classes("w-full items-center gap-3 q-px-md q-py-sm")
            .style("border-top: 1px solid #eeeeee")
        ):
            ui.icon("check_circle", color="positive", size="20px")
            with ui.column().classes("gap-0"):
                ui.label(point.created_at.astimezone().strftime("%b %d, %Y %H:%M")).classes(
                    "text-body2 text-weight-medium"
                )
                ui.label(
                    ", ".join(_DATABASE_LABELS.get(name, name) for name in point.databases)
                ).classes("text-caption text-grey-7")
            ui.space()
            ui.label(format_size(point.size_bytes)).classes("text-body2 text-grey-7")
            ui.button("Restore", on_click=lambda: self._show_restore(point)).props(
                "flat dense color=primary"
            )

    def _show_message(self, icon: str, message: str) -> None:
        if not self._rows:
            return
        self._rows.clear()
        with self._rows, ui.column().classes("w-full items-center q-pa-lg gap-2"):
            ui.icon(icon, color="grey-5", size="36px")
            ui.label(message).classes("text-body2 text-grey-7 text-center")

    @staticmethod
    def _show_restore(point: RestorePoint) -> None:
        command = restore_command(point)
        with ui.dialog() as dialog, ui.card().classes("q-pa-md gap-3").style("max-width: 680px"):
            ui.label("Restore this backup").classes("text-h6")
            ui.label(
                "On a new computer, use the same .env file, including DUCKBRICKS_SECRET_KEY and "
                "the storage settings. Stop DuckBricks on the old computer first: two running "
                "copies would overwrite each other's files."
            ).classes("text-body2")
            for title, text in (
                ("1. Start only PostgreSQL", "docker compose up -d --wait postgres"),
                ("2. Restore", command),
                ("3. Start everything", "docker compose up -d --wait"),
            ):
                ui.label(title).classes("text-body2 text-weight-medium")
                ui.code(text, language="bash").classes("w-full")
            ui.label(
                "On a computer that already has data, run docker compose stop first and add "
                "--replace to step 2. The current databases are kept under a new name."
            ).classes("text-body2 text-grey-7")
            ui.button("Close", on_click=dialog.close).props("flat").classes("self-end")
        dialog.open()
