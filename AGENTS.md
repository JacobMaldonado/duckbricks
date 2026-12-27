# DuckBricks Agent Guide

This file contains durable repository guidance for coding agents. Keep detailed design and
architecture explanations in the linked documents rather than duplicating them here.

## Read First

Before planning or implementing a change, read the sources relevant to the task:

- `README.md` for the product overview, local setup, services, and routes.
- `docs/ARCHITECTURE.md` for system boundaries, component ownership, persistence, and data flow.
- `docs/DESIGN_SYSTEM.md` for UI layout, styling, components, icons, and accessibility.
- `docs/TECHNICAL_REVIEW_BACKLOG.md` when evaluating deferred or future improvements.
- `.github/copilot-instructions.md` for the repository's shared engineering expectations.

If implementation direction changes an established architecture or UI decision, identify the
drift and update the corresponding document as part of the change. Do not leave documentation
describing behavior that is no longer true.

## Product and Architecture Invariants

- DuckBricks is a self-hosted data platform built with NiceGUI, DuckDB, DuckLake, PostgreSQL,
  Prefect, and Marimo.
- `app/main.py` owns application startup and page registration.
- NiceGUI pages and reusable UI components live under `app/ui/`.
- Business logic belongs under `app/services/`; UI callbacks should delegate to services instead
  of owning persistence or orchestration logic.
- PostgreSQL stores application state and the DuckLake catalog metadata. DuckDB is the query
  engine. Do not introduce a second source of truth for the same state.
- Prefect is authoritative for job run state, task state, timing, schedules, and logs. DuckBricks
  stores job definitions, workspace sources, dependency edges, and Prefect deployment IDs.
- Job tasks created or edited through the UI use workspace-relative `.sql` or `.py` files. Inline
  source exists only as a compatibility path for legacy jobs and must not be reintroduced into the
  current editor without an explicit product decision.
- Default jobs (PostgreSQL backup, lake compaction, lake vacuum) are ordinary jobs with one built-in
  task whose validated settings live in `job_tasks.configuration`. Backups stay outside the DuckLake
  data path, and vacuum must never delete files that a stored backup still needs.
- Jobs support explicit directed acyclic graphs, including independent roots, branches, and joins.
  Validate missing dependencies, self-dependencies, and cycles before persistence or execution.
- Workspace paths must resolve inside the configured workspace root. Never weaken the existing
  path traversal protections.
- Application schema evolution currently uses additive, idempotent startup migrations in
  `app/services/database/session.py`. Alembic is installed but is not yet the active migration
  mechanism.

## Current Product Decisions

- The Metastore Workbench is the selected metastore experience.
- Quality, usage, tags, and lineage remain intentionally unconfigured until dedicated DuckBricks
  services and product semantics exist. Preserve honest empty states instead of fabricated data.
- Table and view descriptions come from available catalog comments.
- The navigation drawer does not collapse automatically for Marimo notebooks. Its bottom control
  switches between icons with labels and icons-only mode; the current route remains highlighted.
- SQL and other CodeMirror editors should fill the available workspace height, including for empty
  files.
- Interactive Query results default to 1,000 displayed rows and are always capped at 32 MiB of
  normalized browser row data. CSV export and clipboard copy operate on that bounded display
  window. This presentation policy must not change SQL Job semantics.
- Query tabs are durable PostgreSQL-backed drafts. Draft content autosaves, while workspace `.sql`
  files change only through explicit Save or Save As; preserve external-file revision checks and
  browser recovery when changing the editor workflow.
- Query completion is scoped to the active SQL statement. Referenced-table columns, types, and
  source aliases rank ahead of the intentionally small generic SQL vocabulary.

## Engineering Standards

- Prefer the simplest implementation that correctly fits the existing architecture.
- Use clear names, small focused units, typed interfaces, and explicit responsibilities.
- Reuse existing services and components before adding parallel abstractions.
- Apply object-oriented or design patterns when they clarify ownership or enable substitution;
  do not add patterns solely for ceremony.
- Avoid comments that repeat the code. Document non-obvious intent, constraints, or algorithms.
- Preserve backward compatibility deliberately. If compatibility cannot be retained, explain the
  migration path and update documentation.
- Do not add production dependencies without explaining why the existing stack cannot satisfy the
  requirement.

## UI Expectations

- Follow `docs/DESIGN_SYSTEM.md` and the existing NiceGUI/Quasar visual language.
- Build responsive layouts that remain usable on narrow screens.
- Use visible labels or accessible names for interactive icon-only controls.
- Include useful loading, empty, disabled, and error states for asynchronous services.
- Prefer native DuckBricks views for core workflows while retaining links to specialist tools such
  as the Prefect UI when deeper inspection is useful.

## Testing and Validation

- Add or update tests for behavioral changes and regressions.
- Run focused tests while iterating, then use the relevant repository-wide gates before handoff.
- Dependencies and commands are managed through Poetry.

```bash
poetry run ruff format app tests
poetry run ruff check app tests
poetry run mypy app tests
poetry run pytest
poetry run pre-commit run --all-files
```

For changes that affect service startup, PostgreSQL migrations, Prefect execution, or rendered
routes, also rebuild and smoke-test the affected Compose services:

```bash
docker compose up -d --build --wait
```

## Git and Workspace Safety

- Treat existing uncommitted changes as user-owned. Preserve unrelated modifications and avoid
  broad rewrites that obscure them.
- Do not commit unless the user explicitly requests a commit.
- When commits are requested, create small focused commits with descriptive messages.
- Never use destructive Git or filesystem commands to discard user work without explicit approval.
- Keep temporary experiments uncommitted when the user intends to compare or discard them.

## Context Maintenance

- Keep this file concise and limited to stable rules and accepted product decisions.
- Put implementation explanations in `docs/ARCHITECTURE.md`.
- Put visual conventions in `docs/DESIGN_SYSTEM.md`.
- Put deferred suggestions and open improvements in `docs/TECHNICAL_REVIEW_BACKLOG.md`.
- Use Git history for completed work; do not turn this file into a chronological project log.
