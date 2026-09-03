"""Workspace file operations for persistent Query Editor drafts."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from app.services.database.models.app import QueryTab
from app.services.query.tab_service import QueryTabService
from app.services.workspace import WorkspaceService


class WorkspaceFileChangedError(RuntimeError):
    """Raised before replacing a workspace file changed outside the Query Editor."""


class WorkspaceFileExistsError(RuntimeError):
    """Raised when Save As would replace an existing workspace file."""


class WorkspaceFileAlreadyOpenError(RuntimeError):
    """Raised when Save As targets a file bound to another query tab."""


@dataclass(frozen=True)
class OpenedQueryDocument:
    """Result of opening a workspace SQL file in the Query Editor."""

    tab: QueryTab
    created: bool


class QueryWorkspaceDocumentService:
    """Coordinates Query Editor drafts with explicit workspace file saves."""

    def __init__(
        self,
        tab_service: QueryTabService,
        workspace_service: WorkspaceService,
    ) -> None:
        self._tab_service = tab_service
        self._workspace_service = workspace_service

    def open_file(self, relative_path: str) -> OpenedQueryDocument:
        """Open a SQL file, reusing an existing bound tab when available."""
        normalized_path = self._normalize_sql_path(relative_path)
        existing = self._tab_service.find_by_workspace_path(normalized_path)
        if existing is not None:
            return OpenedQueryDocument(existing, created=False)

        content = self._workspace_service.read_file(normalized_path)
        revision = self.content_revision(content)
        tab = self._tab_service.create_tab(
            Path(normalized_path).name,
            content,
            workspace_path=normalized_path,
            workspace_revision=revision,
        )
        return OpenedQueryDocument(tab, created=True)

    def save(self, tab_id: int, content: str, *, overwrite_external: bool = False) -> QueryTab:
        """Save a bound tab after checking that its file revision is unchanged."""
        tab = self._tab_service.get_tab(tab_id)
        if not tab.workspace_path:
            raise ValueError("The query tab is not bound to a workspace file")
        normalized_path = self._normalize_sql_path(tab.workspace_path)
        try:
            current_content = self._workspace_service.read_file(normalized_path)
        except FileNotFoundError:
            current_content = None
        current_revision = (
            self.content_revision(current_content) if current_content is not None else None
        )
        if (
            not overwrite_external
            and tab.workspace_revision is not None
            and current_revision != tab.workspace_revision
        ):
            raise WorkspaceFileChangedError(f"'{normalized_path}' changed outside the Query Editor")
        return self._write_and_bind(tab_id, normalized_path, content)

    def save_as(
        self,
        tab_id: int,
        relative_path: str,
        content: str,
        *,
        overwrite: bool = False,
    ) -> QueryTab:
        """Save a tab under a workspace path and bind the draft to it."""
        normalized_path = self._normalize_sql_path(relative_path)
        existing_tab = self._tab_service.find_by_workspace_path(normalized_path)
        if existing_tab is not None and existing_tab.id != tab_id:
            raise WorkspaceFileAlreadyOpenError(
                f"'{normalized_path}' is already open in another query tab"
            )
        target = Path(self._workspace_service.absolute_path(normalized_path))
        if target.exists() and not overwrite:
            raise WorkspaceFileExistsError(f"'{normalized_path}' already exists")
        return self._write_and_bind(tab_id, normalized_path, content)

    def reload(self, tab_id: int) -> QueryTab:
        """Discard a bound draft and reload the current workspace file content."""
        tab = self._tab_service.get_tab(tab_id)
        if not tab.workspace_path:
            raise ValueError("The query tab is not bound to a workspace file")
        normalized_path = self._normalize_sql_path(tab.workspace_path)
        content = self._workspace_service.read_file(normalized_path)
        return self._tab_service.bind_workspace_file(
            tab_id,
            name=Path(normalized_path).name,
            sql_content=content,
            workspace_path=normalized_path,
            workspace_revision=self.content_revision(content),
        )

    @staticmethod
    def content_revision(content: str) -> str:
        """Return a stable revision for workspace conflict detection."""
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    def _write_and_bind(self, tab_id: int, path: str, content: str) -> QueryTab:
        self._workspace_service.write_file(path, content)
        return self._tab_service.bind_workspace_file(
            tab_id,
            name=Path(path).name,
            sql_content=content,
            workspace_path=path,
            workspace_revision=self.content_revision(content),
        )

    def _normalize_sql_path(self, relative_path: str) -> str:
        normalized_path = self._workspace_service.relative_path(
            self._workspace_service.absolute_path(relative_path.strip())
        )
        if Path(normalized_path).suffix.lower() != ".sql":
            raise ValueError("Query workspace files must use the .sql extension")
        return normalized_path
