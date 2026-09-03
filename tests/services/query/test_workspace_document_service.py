"""Tests for explicit workspace SQL open/save behavior."""

from unittest.mock import MagicMock

import pytest

from app.services.query.workspace_document_service import (
    QueryWorkspaceDocumentService,
    WorkspaceFileAlreadyOpenError,
    WorkspaceFileChangedError,
    WorkspaceFileExistsError,
)
from app.services.workspace import WorkspaceService


def _tab(
    tab_id: int,
    *,
    name: str = "Query 1",
    content: str = "",
    path: str | None = None,
    revision: str | None = None,
):
    tab = MagicMock()
    tab.id = tab_id
    tab.name = name
    tab.sql_content = content
    tab.workspace_path = path
    tab.workspace_revision = revision
    return tab


@pytest.fixture
def workspace(tmp_path):
    return WorkspaceService(str(tmp_path))


@pytest.fixture
def tab_service():
    return MagicMock()


@pytest.fixture
def document_service(tab_service, workspace):
    return QueryWorkspaceDocumentService(tab_service, workspace)


def test_open_file_creates_bound_tab(document_service, tab_service, workspace):
    workspace.write_file("queries/report.sql", "SELECT 1")
    tab_service.find_by_workspace_path.return_value = None
    created = _tab(2, name="report.sql", content="SELECT 1", path="queries/report.sql")
    tab_service.create_tab.return_value = created

    result = document_service.open_file("queries/report.sql")

    assert result.created is True
    assert result.tab is created
    tab_service.create_tab.assert_called_once_with(
        "report.sql",
        "SELECT 1",
        workspace_path="queries/report.sql",
        workspace_revision=document_service.content_revision("SELECT 1"),
    )


def test_open_file_reuses_existing_bound_tab(document_service, tab_service):
    existing = _tab(2, path="queries/report.sql")
    tab_service.find_by_workspace_path.return_value = existing

    result = document_service.open_file("queries/report.sql")

    assert result.created is False
    assert result.tab is existing
    tab_service.create_tab.assert_not_called()


def test_save_writes_bound_file_and_updates_revision(document_service, tab_service, workspace):
    workspace.write_file("report.sql", "SELECT 1")
    original_revision = document_service.content_revision("SELECT 1")
    bound = _tab(1, path="report.sql", revision=original_revision)
    saved = _tab(1, name="report.sql", content="SELECT 2", path="report.sql")
    tab_service.get_tab.return_value = bound
    tab_service.bind_workspace_file.return_value = saved

    result = document_service.save(1, "SELECT 2")

    assert result is saved
    assert workspace.read_file("report.sql") == "SELECT 2"
    tab_service.bind_workspace_file.assert_called_once_with(
        1,
        name="report.sql",
        sql_content="SELECT 2",
        workspace_path="report.sql",
        workspace_revision=document_service.content_revision("SELECT 2"),
    )


def test_save_detects_external_file_change(document_service, tab_service, workspace):
    workspace.write_file("report.sql", "changed elsewhere")
    tab_service.get_tab.return_value = _tab(
        1,
        path="report.sql",
        revision=document_service.content_revision("original"),
    )

    with pytest.raises(WorkspaceFileChangedError, match="changed outside"):
        document_service.save(1, "local draft")

    assert workspace.read_file("report.sql") == "changed elsewhere"
    tab_service.bind_workspace_file.assert_not_called()


def test_save_can_explicitly_overwrite_external_change(document_service, tab_service, workspace):
    workspace.write_file("report.sql", "changed elsewhere")
    tab_service.get_tab.return_value = _tab(
        1,
        path="report.sql",
        revision=document_service.content_revision("original"),
    )
    tab_service.bind_workspace_file.return_value = _tab(1, path="report.sql")

    document_service.save(1, "local draft", overwrite_external=True)

    assert workspace.read_file("report.sql") == "local draft"


def test_save_as_requires_confirmation_before_replacing_file(
    document_service, tab_service, workspace
):
    workspace.write_file("report.sql", "existing")
    tab_service.find_by_workspace_path.return_value = None

    with pytest.raises(WorkspaceFileExistsError, match="already exists"):
        document_service.save_as(1, "report.sql", "new")

    assert workspace.read_file("report.sql") == "existing"


def test_save_as_rejects_path_open_in_another_tab(document_service, tab_service):
    tab_service.find_by_workspace_path.return_value = _tab(2, path="report.sql")

    with pytest.raises(WorkspaceFileAlreadyOpenError, match="another query tab"):
        document_service.save_as(1, "report.sql", "SELECT 1")


@pytest.mark.parametrize("path", ["report.py", "../outside.sql", "/tmp/outside.sql"])
def test_only_safe_workspace_sql_paths_are_allowed(document_service, path):
    with pytest.raises(ValueError):
        document_service.open_file(path)


def test_reload_replaces_draft_with_current_workspace_content(
    document_service, tab_service, workspace
):
    workspace.write_file("report.sql", "SELECT fresh")
    tab_service.get_tab.return_value = _tab(1, path="report.sql", content="SELECT stale")
    reloaded = _tab(1, name="report.sql", content="SELECT fresh", path="report.sql")
    tab_service.bind_workspace_file.return_value = reloaded

    result = document_service.reload(1)

    assert result is reloaded
    tab_service.bind_workspace_file.assert_called_once_with(
        1,
        name="report.sql",
        sql_content="SELECT fresh",
        workspace_path="report.sql",
        workspace_revision=document_service.content_revision("SELECT fresh"),
    )
