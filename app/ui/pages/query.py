"""Query Workspace page with persistent drafts, workspace files, and SQL completion."""

import json
import time
from collections.abc import Callable
from typing import cast

from nicegui import run, ui

from app.config import WORKSPACE_PATH
from app.services.metastore import manager
from app.services.metastore.asset_service import AssetPath
from app.services.query import (
    DEFAULT_QUERY_ROW_LIMIT,
    QUERY_ROW_LIMIT_OPTIONS,
    QueryEngine,
    QueryTabService,
    QueryWorkspaceDocumentService,
    WorkspaceFileAlreadyOpenError,
    WorkspaceFileChangedError,
    WorkspaceFileExistsError,
)
from app.services.workspace import WorkspaceService
from app.ui.components.catalog_browser import render_hierarchy_tree
from app.ui.components.layout import layout_frame
from app.ui.components.results_grid import ResultsGrid
from app.ui.components.workspace_file_picker import WorkspaceFilePicker, WorkspaceSaveDialog

_AUTOSAVE_INTERVAL_SECONDS = 0.75


def _find_node(nodes: list[dict], node_id: str) -> dict | None:
    """Recursively find a node by ID in the tree."""
    for node in nodes:
        if node["id"] == node_id:
            return node
        children = node.get("children", [])
        if children:
            found = _find_node(children, node_id)
            if found:
                return found
    return None


def _build_catalog_tree() -> ui.tree:
    """Build the catalog hierarchy tree with lazy loading."""

    def load_tree_nodes() -> list[dict]:
        if not manager.is_initialized:
            return []
        try:
            catalogs = manager.list_catalogs()
            return [
                {
                    "id": cat,
                    "label": f"📁 {cat}",
                    "children": [],
                }
                for cat in catalogs
            ]
        except Exception:
            return []

    nodes = load_tree_nodes()
    tree = ui.tree(
        nodes=nodes,
        node_key="id",
        label_key="label",
    ).classes("w-full")

    async def on_expand(e):
        expanded_ids = e.value if isinstance(e.value, set) else {e.value}

        for node_id in expanded_ids:
            node = _find_node(tree._props["nodes"], node_id)
            if node is None:
                continue
            if node.get("children") and node["children"][0].get("id") != "__loading__":
                continue

            parts = node_id.split(".")
            try:
                if len(parts) == 1:
                    catalog = parts[0]
                    schemas = manager.list_schemas(catalog)
                    node["children"] = [
                        {
                            "id": f"{catalog}.{schema}",
                            "label": f"📂 {schema}",
                            "children": [],
                        }
                        for schema in schemas
                    ]
                elif len(parts) == 2:
                    catalog, schema = parts
                    tables = manager.list_tables_in_schema(catalog, schema)
                    node["children"] = [
                        {
                            "id": (f"{catalog}.{schema}.{table}"),
                            "label": f"📋 {table}",
                        }
                        for table in tables
                    ]
            except Exception:
                node["children"] = []

        tree.update()

    tree.on("expand", on_expand)
    return tree


def _render_results(results_container, result: dict):
    """Render query results using AG Grid with typed headers."""
    ResultsGrid().render(results_container, result, show_export_actions=True)


async def _execute_query_for_display(
    query_engine: QueryEngine,
    sql: str,
    row_limit: int,
) -> dict:
    """Run synchronous DuckDB work outside NiceGUI's event-loop thread."""
    result = await run.io_bound(query_engine.execute_for_display, sql, row_limit)
    return cast(dict, result)


def query_workspace(initial_table: str | None = None):
    """Render the Query Workspace page."""
    layout_frame()

    ui.query("body").style("overflow: hidden")
    ui.add_head_html("""
    <style>
    .cm-editor .cm-tooltip-autocomplete {
        z-index: 9999 !important;
    }
    .cm-editor { overflow: visible !important; }
    .query-tab-bar { border-bottom: 1px solid #e0e0e0; }
    .query-tab-chip { cursor: pointer; user-select: none; }
    .query-tab-chip.active { background: #1976d2 !important; color: white !important; }
    .query-tab-chip .close-btn { opacity: 0.6; }
    .query-tab-chip .close-btn:hover { opacity: 1; }
    .query-tab-chip .dirty-marker { color: #f57c00; }
    .query-tab-rename-input { font-size: 13px; border: none; outline: none;
        background: transparent; color: inherit; width: 120px; }
    </style>
    """)

    if not manager.is_initialized:
        with ui.column().classes("q-pa-lg w-full items-center"):
            ui.label("Metastore is not initialized.").classes("text-h5 text-warning")
            status_label = ui.label("").classes("text-caption")

            async def do_init():
                try:
                    manager.initialize()
                    status_label.set_text("✅ Initialized!")
                    ui.navigate.to("/query")
                except Exception as e:
                    status_label.set_text(f"❌ Error: {e}")

            ui.button("Initialize Metastore", icon="play_arrow", on_click=do_init)
        return

    query_engine = QueryEngine(manager)
    results_grid = ResultsGrid()
    tab_service = QueryTabService()
    workspace_service = WorkspaceService(WORKSPACE_PATH)
    document_service = QueryWorkspaceDocumentService(tab_service, workspace_service)

    all_tabs = tab_service.list_tabs()
    if not all_tabs:
        tab_service.ensure_default()
        all_tabs = tab_service.list_tabs()

    active_tab_id: list[int] = [all_tabs[0].id]
    _add_tab_holder: list = [None]
    tab_actions: dict[str, Callable[..., None]] = {}
    file_actions: dict[str, Callable[..., None]] = {}
    pending_drafts: dict[int, str] = {}
    suppress_editor_events = [False]

    with (
        ui.splitter(value=20, limits=(10, 40))
        .classes("w-full")
        .style("height: calc(100vh - 64px)") as h_splitter
    ):
        with h_splitter.before:
            with ui.column().classes("w-full h-full p-0"):
                ui.label("Catalog Browser").classes("text-subtitle2 q-pa-sm bg-grey-2").style(
                    "margin: 0"
                )
                with ui.scroll_area().classes("w-full").style("flex: 1"):
                    tree_container = ui.column().classes("w-full")

        with h_splitter.after:
            with ui.splitter(
                horizontal=True,
                value=40,
                limits=(15, 85),
            ).classes("w-full h-full") as v_splitter:
                with v_splitter.before:
                    with ui.column().classes("w-full h-full p-0 gap-0"):
                        with (
                            ui.row()
                            .classes("w-full items-center q-pa-xs bg-grey-1 gap-2 query-tab-bar")
                            .style("flex-shrink: 0; flex-wrap: nowrap; overflow-x: auto;")
                        ):
                            execute_btn = (
                                ui.button("Execute", icon="play_arrow")
                                .props("color=primary dense")
                                .tooltip("Shift+Enter")
                            )
                            row_limit_select = (
                                ui.select(
                                    options={
                                        limit: f"{limit:,}" for limit in QUERY_ROW_LIMIT_OPTIONS
                                    },
                                    value=DEFAULT_QUERY_ROW_LIMIT,
                                    label="Rows",
                                )
                                .props("dense outlined options-dense")
                                .style("width: 110px")
                            )
                            row_limit_select.tooltip(
                                "Maximum rows shown; browser results are also capped at 32 MiB"
                            )
                            ui.separator().props("vertical")
                            ui.button(
                                "Open",
                                icon="folder_open",
                                on_click=lambda: file_actions["open"](),
                            ).props("flat dense color=grey-8").tooltip("Open workspace SQL file")
                            ui.button(
                                "Save",
                                icon="save",
                                on_click=lambda: file_actions["save"](),
                            ).props("flat dense color=grey-8").tooltip(
                                "Save workspace file (Ctrl/Cmd+S)"
                            )
                            ui.button(
                                icon="save_as",
                                on_click=lambda: file_actions["save_as"](),
                            ).props("flat dense round color=grey-8 aria-label=Save-as").tooltip(
                                "Save as workspace SQL file"
                            )
                            draft_status_label = ui.label("Draft saved").classes(
                                "text-caption text-grey-6"
                            )
                            status_label = ui.label("").classes("text-caption text-grey")
                            tab_bar_row = (
                                ui.row()
                                .classes("items-center gap-1")
                                .style("flex-wrap: nowrap; overflow-x: auto;")
                            )
                            ui.button(icon="add", on_click=lambda: _add_tab_holder[0]()).props(
                                "flat dense round size=sm"
                            ).tooltip("New tab")

                        initial_tab = all_tabs[0]
                        editor_value = initial_tab.sql_content or ""
                        if initial_table:
                            try:
                                table_path = AssetPath.parse(initial_table)
                                editor_value = (
                                    f"SELECT * FROM {table_path.sql_identifier} LIMIT 100;"
                                )
                            except ValueError:
                                pass
                        editor = (
                            ui.codemirror(
                                value=editor_value,
                                language="SQL",
                                theme="githubLight",
                            )
                            .classes("w-full")
                            .style("flex: 1; overflow: visible")
                        )

                        _editor_id = editor.id
                        _cache_bust = int(time.time())
                        ui.run_javascript(
                            f"import('/static/sql_completion.js?v={_cache_bust}')"
                            f".then(m => m.mount({_editor_id}, {{"
                            f"  onExecute: () => emitEvent('execute-query'),"
                            f"  onSave: () => emitEvent('save-query'),"
                            f"  tabId: {initial_tab.id}"
                            f"}}))"
                            f".catch(e => console.error('[sql_completion]', e))"
                        )

                with v_splitter.after:
                    results_container = ui.column().classes("w-full h-full p-0 gap-0")
                    with results_container:
                        ui.label("Results will appear here").classes(
                            "text-caption text-grey q-pa-md"
                        )

                def mark_browser_draft_persisted(tab_id: int, content: str) -> None:
                    ui.run_javascript(
                        f"import('/static/sql_completion.js?v={_cache_bust}')"
                        f".then(m => m.markDraftPersisted({tab_id}, {json.dumps(content)}))"
                    )

                def flush_pending_drafts(
                    tab_id: int | None = None,
                    *,
                    update_ui: bool = True,
                ) -> None:
                    target_ids = [tab_id] if tab_id is not None else list(pending_drafts)
                    saved_current_tab = False
                    for target_id in target_ids:
                        if target_id not in pending_drafts:
                            continue
                        content = pending_drafts[target_id]
                        try:
                            tab_service.update_content(target_id, content)
                        except Exception as exc:
                            if update_ui:
                                draft_status_label.set_text("Save failed")
                                ui.notify(f"Could not save query draft: {exc}", type="negative")
                            continue
                        if pending_drafts.get(target_id) == content:
                            del pending_drafts[target_id]
                            if update_ui:
                                mark_browser_draft_persisted(target_id, content)
                        saved_current_tab = saved_current_tab or target_id == active_tab_id[0]
                    if update_ui and saved_current_tab:
                        draft_status_label.set_text("Draft saved")

                def on_editor_change(event) -> None:
                    if suppress_editor_events[0]:
                        return
                    tab_id = active_tab_id[0]
                    pending_drafts[tab_id] = event.value or ""
                    draft_status_label.set_text("Editing…")
                    mark_edited = tab_actions.get("mark_edited")
                    if callable(mark_edited):
                        mark_edited(tab_id)

                editor.on_value_change(on_editor_change)
                if editor_value != (initial_tab.sql_content or ""):
                    pending_drafts[initial_tab.id] = editor_value
                    draft_status_label.set_text("Editing…")
                ui.timer(_AUTOSAVE_INTERVAL_SECONDS, flush_pending_drafts)
                ui.context.client.on_disconnect(lambda: flush_pending_drafts(update_ui=False))

                async def run_query():
                    flush_pending_drafts(active_tab_id[0])
                    selected = await ui.run_javascript(f"""
                        (() => {{
                            const comp = getElement({_editor_id});
                            if (!comp || !comp.editor) return '';
                            const state = comp.editor.state;
                            const sel = state.selection.main;
                            return sel.empty ? '' : state.sliceDoc(sel.from, sel.to);
                        }})();
                    """)
                    sql = selected.strip() if selected and selected.strip() else editor.value
                    if not sql or not sql.strip():
                        ui.notify("Please enter a SQL query.", type="warning")
                        return

                    execute_btn.disable()
                    row_limit_select.disable()
                    status_label.set_text("⏳ Running...")

                    try:
                        row_limit = int(row_limit_select.value or DEFAULT_QUERY_ROW_LIMIT)
                        result = await _execute_query_for_display(
                            query_engine,
                            sql.strip(),
                            row_limit,
                        )
                        results_grid.render(
                            results_container,
                            result,
                            show_export_actions=True,
                        )
                        if result.get("success"):
                            status_label.set_text("")
                            ui.run_javascript(
                                f"import('/static/sql_completion.js?v={_cache_bust}')"
                                f".then(m => m.refreshSchema({_editor_id}))"
                            )
                        else:
                            status_label.set_text("❌ Error")
                    except Exception as e:
                        results_container.clear()
                        with results_container:
                            ui.label(f"❌ {e}").classes("text-negative q-pa-md")
                        status_label.set_text("❌ Error")
                    finally:
                        execute_btn.enable()
                        row_limit_select.enable()

                execute_btn.on_click(run_query)
                ui.on("execute-query", lambda _: run_query())
                ui.on("save-query", lambda _: file_actions["save"]())

                def insert_into_editor(path: str) -> None:
                    editor_id = editor.id
                    ui.run_javascript(f"""
                        (function() {{
                            const comp = getElement({editor_id});
                            if (!comp || !comp.editor) return;
                            const view = comp.editor;
                            view.dispatch(view.state.replaceSelection(' {path} '));
                            view.focus();
                        }})();
                    """)

                ui.run_javascript("""
                    const editorEl = document.querySelector('.cm-editor');
                    if (editorEl) {
                        editorEl.addEventListener('dragover', e => e.preventDefault());
                        editorEl.addEventListener('drop', e => {
                            e.preventDefault();
                            const path = e.dataTransfer.getData('text/plain');
                            if (path && !path.startsWith('__')) {
                                emitEvent('editor-drop', path);
                            }
                        });
                    }
                """)
                ui.on("editor-drop", lambda e: insert_into_editor(e.args))

        render_hierarchy_tree(
            tree_container,
            on_insert_to_editor=insert_into_editor,
        )

    def refresh_after_workspace_save(tab) -> None:
        pending_drafts.pop(tab.id, None)
        mark_browser_draft_persisted(tab.id, tab.sql_content)
        refresh_tab = tab_actions.get("refresh")
        if callable(refresh_tab):
            refresh_tab(tab)
        set_dirty = tab_actions.get("set_dirty")
        if callable(set_dirty):
            set_dirty(tab.id, False)
        draft_status_label.set_text(f"Saved to {tab.workspace_path}")

    def open_workspace_path(relative_path: str) -> None:
        flush_pending_drafts(active_tab_id[0])
        try:
            opened = document_service.open_file(relative_path)
        except Exception as exc:
            ui.notify(f"Could not open workspace query: {exc}", type="negative")
            return
        add_or_activate = tab_actions.get("add_or_activate")
        if callable(add_or_activate):
            add_or_activate(opened.tab)
        ui.notify(
            f"{'Opened' if opened.created else 'Focused'}: {relative_path}",
            type="positive",
        )

    def open_workspace_dialog() -> None:
        current_tab = tab_service.get_tab(active_tab_id[0])
        WorkspaceFilePicker(
            workspace_service,
            open_workspace_path,
            extensions=(".sql",),
            selected_path=current_tab.workspace_path,
        ).open()

    def reload_workspace_file() -> None:
        tab_id = active_tab_id[0]
        try:
            tab = document_service.reload(tab_id)
        except Exception as exc:
            ui.notify(f"Could not reload workspace query: {exc}", type="negative")
            return
        pending_drafts.pop(tab_id, None)
        ui.run_javascript(
            f"import('/static/sql_completion.js?v={_cache_bust}')"
            f".then(m => m.discardDraftRecovery({tab_id}))"
        )
        load_tab = tab_actions.get("load")
        if callable(load_tab):
            load_tab(tab)
        draft_status_label.set_text(f"Reloaded {tab.workspace_path}")

    def show_external_change_dialog() -> None:
        with ui.dialog() as dialog, ui.card().style("min-width: 440px"):
            ui.label("Workspace file changed").classes("text-h6")
            ui.label(
                "The file was modified outside this Query Editor. Reload it, overwrite it, "
                "or save this draft under another name."
            ).classes("text-body2 text-grey-7")

            def reload_and_close() -> None:
                dialog.close()
                reload_workspace_file()

            def save_as_and_close() -> None:
                dialog.close()
                save_as_workspace_dialog()

            def overwrite_and_close() -> None:
                dialog.close()
                save_workspace_file(True)

            with ui.row().classes("w-full justify-end gap-2 q-mt-md"):
                ui.button("Reload file", on_click=reload_and_close).props("flat color=grey-7")
                ui.button("Save as", on_click=save_as_and_close).props("flat color=primary")
                ui.button("Overwrite", on_click=overwrite_and_close).props("color=negative")
        dialog.open()

    def save_workspace_file(overwrite_external: bool = False) -> None:
        tab_id = active_tab_id[0]
        content = editor.value or ""
        flush_pending_drafts(tab_id)
        tab = tab_service.get_tab(tab_id)
        if not tab.workspace_path:
            save_as_workspace_dialog()
            return
        try:
            saved_tab = document_service.save(
                tab_id,
                content,
                overwrite_external=overwrite_external,
            )
        except WorkspaceFileChangedError:
            show_external_change_dialog()
            return
        except Exception as exc:
            ui.notify(f"Could not save workspace query: {exc}", type="negative")
            return
        refresh_after_workspace_save(saved_tab)
        ui.notify(f"Saved: {saved_tab.workspace_path}", type="positive")

    def save_as_workspace_path(relative_path: str, *, overwrite: bool = False) -> None:
        tab_id = active_tab_id[0]
        content = editor.value or ""
        flush_pending_drafts(tab_id)
        try:
            saved_tab = document_service.save_as(
                tab_id,
                relative_path,
                content,
                overwrite=overwrite,
            )
        except WorkspaceFileExistsError:
            with ui.dialog() as dialog, ui.card().style("min-width: 420px"):
                ui.label("Replace workspace file?").classes("text-h6")
                ui.label(f"'{relative_path}' already exists.").classes("text-body2 text-grey-7")

                def replace_and_close() -> None:
                    dialog.close()
                    save_as_workspace_path(relative_path, overwrite=True)

                with ui.row().classes("w-full justify-end gap-2 q-mt-md"):
                    ui.button("Cancel", on_click=dialog.close).props("flat color=grey-7")
                    ui.button("Replace", on_click=replace_and_close).props("color=negative")
            dialog.open()
            return
        except WorkspaceFileAlreadyOpenError as exc:
            ui.notify(str(exc), type="warning")
            return
        except Exception as exc:
            ui.notify(f"Could not save workspace query: {exc}", type="negative")
            return
        refresh_after_workspace_save(saved_tab)
        ui.notify(f"Saved: {saved_tab.workspace_path}", type="positive")

    def save_as_workspace_dialog() -> None:
        tab = tab_service.get_tab(active_tab_id[0])
        if tab.workspace_path:
            suggested_path = tab.workspace_path
        else:
            safe_stem = "_".join(tab.name.lower().split()) or "query"
            suggested_path = f"{safe_stem}.sql"
        WorkspaceSaveDialog(
            workspace_service,
            save_as_workspace_path,
            suggested_path=suggested_path,
        ).open()

    file_actions.update(
        {
            "open": open_workspace_dialog,
            "save": save_workspace_file,
            "save_as": save_as_workspace_dialog,
        }
    )

    _build_tab_bar(
        tab_bar_row,
        all_tabs,
        active_tab_id,
        editor,
        tab_service,
        _add_tab_holder,
        tab_actions,
        flush_pending_drafts,
        suppress_editor_events,
        _editor_id,
        _cache_bust,
        document_service,
    )

    async def restore_active_tab() -> None:
        restored_id = await ui.run_javascript(
            "Number(localStorage.getItem('duckbricks.query.activeTab') || 0)"
        )
        activate = tab_actions.get("activate")
        if callable(activate) and any(tab.id == restored_id for tab in tab_service.list_tabs()):
            activate(int(restored_id))

    ui.timer(0.1, restore_active_tab, once=True)


def _build_tab_bar(
    container,
    initial_tabs,
    active_tab_id: list[int],
    editor,
    tab_service: QueryTabService,
    add_tab_holder: list,
    actions_holder: dict[str, Callable[..., None]],
    flush_pending_drafts,
    suppress_editor_events: list[bool],
    editor_id: int,
    cache_bust: int,
    document_service: QueryWorkspaceDocumentService,
) -> None:
    """Render persistent draft tabs and expose actions used by workspace controls."""
    tab_chips: dict[int, ui.element] = {}
    tab_labels: dict[int, ui.label] = {}
    tab_rename_inputs: dict[int, ui.input] = {}
    tab_dirty_markers: dict[int, ui.label] = {}
    tab_tooltips: dict[int, ui.tooltip] = {}
    tab_metadata = {tab.id: tab for tab in initial_tabs}

    def _save_active_content() -> None:
        flush_pending_drafts(active_tab_id[0])

    def _load_tab(tab) -> None:
        active_tab_id[0] = tab.id
        tab_metadata[tab.id] = tab
        _refresh_chip_styles()
        suppress_editor_events[0] = True
        try:
            editor.set_value(tab.sql_content or "")
        finally:
            suppress_editor_events[0] = False
        ui.run_javascript(
            "localStorage.setItem('duckbricks.query.activeTab', "
            f"{json.dumps(str(tab.id))});"
            f"import('/static/sql_completion.js?v={cache_bust}')"
            f".then(m => m.activateDraft({editor_id}, {tab.id}, "
            f"{json.dumps(tab.sql_content or '')}))"
        )

    def _activate_tab(tab_id: int) -> None:
        if tab_id == active_tab_id[0]:
            return
        _save_active_content()
        try:
            tab = tab_service.get_tab(tab_id)
        except ValueError:
            return
        _load_tab(tab)

    def _refresh_chip_styles() -> None:
        for tid, chip in tab_chips.items():
            if tid == active_tab_id[0]:
                chip.classes(add="active")
            else:
                chip.classes(remove="active")

    def _delete_tab(tab_id: int) -> None:
        try:
            tab_service.delete_tab(tab_id)
        except ValueError as exc:
            ui.notify(str(exc), type="warning")
            return

        if tab_id in tab_chips:
            tab_chips[tab_id].delete()
            del tab_chips[tab_id]
            tab_labels.pop(tab_id, None)
            tab_rename_inputs.pop(tab_id, None)
            tab_dirty_markers.pop(tab_id, None)
            tab_tooltips.pop(tab_id, None)
            tab_metadata.pop(tab_id, None)
            ui.run_javascript(
                f"import('/static/sql_completion.js?v={cache_bust}')"
                f".then(m => m.discardDraftRecovery({tab_id}))"
            )

        if active_tab_id[0] == tab_id and tab_chips:
            next_id = next(iter(tab_chips))
            _load_tab(tab_service.get_tab(next_id))

    def _close_tab(tab_id: int) -> None:
        _save_active_content()
        tab = tab_service.get_tab(tab_id)
        is_dirty_workspace_file = bool(
            tab.workspace_path
            and tab.workspace_revision != document_service.content_revision(tab.sql_content or "")
        )
        if not is_dirty_workspace_file:
            _delete_tab(tab_id)
            return
        with ui.dialog() as dialog, ui.card().style("min-width: 420px"):
            ui.label("Close unsaved workspace query?").classes("text-h6")
            ui.label(
                "The draft is preserved across reloads, but closing this tab will discard "
                "changes that have not been saved to its workspace file."
            ).classes("text-body2 text-grey-7")

            def discard_and_close() -> None:
                dialog.close()
                _delete_tab(tab_id)

            with ui.row().classes("w-full justify-end gap-2 q-mt-md"):
                ui.button("Cancel", on_click=dialog.close).props("flat color=grey-7")
                ui.button("Discard and close", on_click=discard_and_close).props("color=negative")
        dialog.open()

    def _add_tab() -> None:
        existing = tab_service.list_tabs()
        name = f"Query {len(existing) + 1}"
        new_tab = tab_service.create_tab(name)
        _render_tab_chip(new_tab)
        _activate_tab(new_tab.id)

    add_tab_holder[0] = _add_tab

    def _render_tab_chip(tab) -> None:
        tab_id = tab.id
        tab_metadata[tab_id] = tab
        with container:
            with (
                ui.element("div")
                .classes("query-tab-chip row items-center q-px-sm q-py-xs rounded-borders gap-1")
                .style("background: #f5f5f5; border: 1px solid #ddd; min-width: 80px;") as chip
            ):
                tab_chips[tab_id] = chip

                label_el = (
                    ui.label(tab.name).classes("text-caption").style("cursor: pointer; flex: 1")
                )
                tab_labels[tab_id] = label_el
                dirty_marker = ui.label("•").classes("text-caption dirty-marker")
                dirty_marker.set_visibility(False)
                tab_dirty_markers[tab_id] = dirty_marker
                rename_input = (
                    ui.input(value=tab.name)
                    .classes("query-tab-rename-input")
                    .style("display: none; flex: 1")
                )
                tab_rename_inputs[tab_id] = rename_input

                def _start_rename(tid: int = tab_id, lbl=label_el, inp=rename_input) -> None:
                    lbl.style("display: none")
                    inp.style("display: inline-block")
                    inp.run_method("focus")

                def _commit_rename(tid: int = tab_id, lbl=label_el, inp=rename_input) -> None:
                    new_name = inp.value.strip() or lbl.text
                    try:
                        tab_service.rename_tab(tid, new_name)
                        lbl.set_text(new_name)
                        tab_metadata[tid] = tab_service.get_tab(tid)
                    except ValueError as exc:
                        ui.notify(str(exc), type="warning")
                    inp.style("display: none")
                    lbl.style("display: inline-block")

                label_el.on("dblclick", lambda _, tid=tab_id: _start_rename(tid))
                rename_input.on("blur", lambda _, tid=tab_id: _commit_rename(tid))
                rename_input.on("keydown.enter", lambda _, tid=tab_id: _commit_rename(tid))
                rename_input.on(
                    "keydown.escape",
                    lambda _, lbl=label_el, inp=rename_input: (
                        inp.style("display: none"),
                        lbl.style("display: inline-block"),
                    ),
                )

                chip.on("click", lambda _, tid=tab_id: _activate_tab(tid))

                ui.button(icon="close", on_click=lambda _, tid=tab_id: _close_tab(tid)).props(
                    "flat dense round size=xs"
                ).classes("close-btn")

                tab_tooltips[tab_id] = ui.tooltip(tab.workspace_path or "Database-backed draft")

        if tab_id == active_tab_id[0]:
            tab_chips[tab_id].classes(add="active")

    def _refresh_tab(tab) -> None:
        tab_metadata[tab.id] = tab
        if tab.id not in tab_chips:
            _render_tab_chip(tab)
            return
        tab_labels[tab.id].set_text(tab.name)
        tab_rename_inputs[tab.id].set_value(tab.name)
        tab_tooltips[tab.id].set_text(tab.workspace_path or "Database-backed draft")

    def _set_dirty(tab_id: int, dirty: bool) -> None:
        marker = tab_dirty_markers.get(tab_id)
        if marker is not None:
            marker.set_visibility(dirty)

    def _mark_edited(tab_id: int) -> None:
        tab = tab_metadata.get(tab_id)
        if tab is not None and tab.workspace_path:
            _set_dirty(tab_id, True)

    def _add_or_activate(tab) -> None:
        if tab.id not in tab_chips:
            _render_tab_chip(tab)
        _activate_tab(tab.id)

    actions_holder.update(
        {
            "activate": _activate_tab,
            "add_or_activate": _add_or_activate,
            "load": _load_tab,
            "refresh": _refresh_tab,
            "set_dirty": _set_dirty,
            "mark_edited": _mark_edited,
        }
    )

    for tab in initial_tabs:
        _render_tab_chip(tab)
        if tab.workspace_path and tab.workspace_revision != document_service.content_revision(
            tab.sql_content or ""
        ):
            _set_dirty(tab.id, True)
