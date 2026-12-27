"""Gallery of predefined jobs shown on the Jobs page."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence

from nicegui import ui

from app.services.database.models.app import Job
from app.services.default_jobs.definitions import DEFAULT_JOBS, DefaultJobTemplate
from app.services.default_jobs.job_factory import template_for

GALLERY_STYLE = "display: grid; grid-template-columns: repeat(auto-fill, minmax(270px, 1fr))"


class DefaultJobsGallery:
    """Offers each default job and links to the ones already configured."""

    def __init__(self, jobs: Sequence[Job]) -> None:
        self._configured: dict[str, list[Job]] = defaultdict(list)
        for job in jobs:
            template = template_for(job)
            if template:
                self._configured[template.key].append(job)

    def render(self) -> None:
        with ui.element("div").classes("w-full gap-4").style(GALLERY_STYLE):
            for template in DEFAULT_JOBS.values():
                self._render_card(template, self._configured[template.key])

    @staticmethod
    def _render_card(template: DefaultJobTemplate, configured: list[Job]) -> None:
        with ui.card().classes("q-pa-md gap-2"):
            ui.icon(template.icon, color="primary", size="30px")
            ui.label(template.title).classes("text-subtitle1 text-weight-medium")
            ui.label(template.description).classes("text-body2 text-grey-7")
            for job in configured:
                with ui.row().classes("w-full items-center gap-2 no-wrap"):
                    ui.icon("check_circle", color="positive", size="18px")
                    ui.link(job.name, f"/jobs/{job.id}").classes("text-body2 ellipsis")
            ui.space()
            ui.button(
                "Add another" if configured else "Set up",
                on_click=lambda: ui.navigate.to(f"/jobs/new/{template.key}"),
            ).props("outline color=primary" if configured else "color=primary")
