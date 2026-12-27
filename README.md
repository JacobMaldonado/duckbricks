# 🦆 DuckBricks

**A self-hosted data platform built on DuckLake and DuckDB**

DuckBricks is a lightweight, self-hosted data platform that provides Databricks-like functionality using [DuckLake](https://ducklake.select/) as its table format and [DuckDB](https://duckdb.org/) as its query engine. It ships a web UI for browsing the catalog, authoring SQL, orchestrating jobs, and managing a notebook-driven workspace.

## Features

- **Metastore Workbench** — Browse catalogs, schema assets, comments, columns, previews, and
  DuckLake history in a three-pane workspace.
- **Query Editor** — Author durable SQL drafts, open or save workspace `.sql` files, use
  source-aware CodeMirror completion, and run bounded browser results safely.
- **Jobs** — Build workspace-backed SQL/Python DAGs, configure timezone-aware schedules,
  and inspect live run, task, and log telemetry from [Prefect](https://docs.prefect.io/).
- **Default jobs** — Configure ready-made PostgreSQL backups, lake compaction, and lake vacuum.
- **Workspace** — File tree, [Marimo](https://marimo.io/) notebooks, and Git integration for versioned data work.
- **Settings** — Configure storage backend and connection settings.

## Tech Stack

- **UI:** [NiceGUI](https://nicegui.io/) 2.x (Quasar 2 + Vue)
- **Query Engine:** [DuckDB](https://duckdb.org/)
- **Table Format:** [DuckLake](https://ducklake.select/)
- **Metastore + App DB:** [PostgreSQL](https://www.postgresql.org/)
- **Orchestration:** [Prefect](https://docs.prefect.io/) 3
- **Notebooks:** [Marimo](https://marimo.io/)
- **Deployment:** Docker Compose

## Quick Start

### Prerequisites

- [Docker](https://docs.docker.com/get-docker/) and [Docker Compose](https://docs.docker.com/compose/install/)

### Run

```bash
git clone https://github.com/JacobMaldonado/duckbricks.git
cd duckbricks
cp .env.example .env   # if present; otherwise configure env vars directly
docker compose up -d --wait
```

The web UI is available at `http://localhost:8082`.

### Services

`docker compose up -d` starts:

| Service | Purpose | Port (host) |
|---------|---------|-------------|
| `duckbricks` | NiceGUI web app | `8082` |
| `postgres` | Metastore + application database | `5432` |
| `prefect-server` | Workflow orchestration (UI proxied at `/prefect-ui`) | `4200` |
| `duckbricks-worker` | Prefect work pool worker | — |
| `marimo` | Notebook server (proxied at `/marimo`) | — |

## Pages

| Route | Description |
|-------|-------------|
| `/explorer` | Metastore Workbench |
| `/query` | Query Editor with SQL autocompletion |
| `/jobs` | Job operations dashboard with live Prefect status |
| `/jobs/new` | Create a scheduled or manual workspace-backed DAG |
| `/jobs?tab=default` | Default jobs: PostgreSQL backup, lake compaction, lake vacuum |
| `/jobs/new/{key}` | Configure a default job |
| `/jobs/{id}` | Job definition, flow graph, recent runs, tasks, and logs |
| `/jobs/{id}/edit` | Edit a job, workspace files, dependencies, and schedule |
| `/workspace` | File tree, Marimo notebooks, Git integration |
| `/settings` | Storage and connection settings |
| `/prefect-ui` | Proxied Prefect UI |
| `/marimo` | Proxied Marimo notebook server |

## Configuration

Configuration is loaded from environment variables (or a `.env` file). See `app/config.py` for the full list.

| Environment Variable | Default | Description |
|----------------------|---------|-------------|
| `DUCKBRICKS_HOST` | `0.0.0.0` | Web server host |
| `DUCKBRICKS_PORT` | `8000` | Web server port (inside the container) |
| `DUCKBRICKS_ENV` | `production` | Set to `development` to enable reload |
| `DUCKBRICKS_DATA_PATH` | `/data/parquet/` | Path for Parquet file storage |
| `DUCKBRICKS_DUCKLAKE_NAME` | `duckbricks` | Name of the DuckLake database |
| `DUCKBRICKS_STORAGE_BACKEND` | `local` | Storage backend (`local`, `s3`, `minio`, `r2`, `gcs`, `azure`) |
| `DUCKBRICKS_WORKSPACE_PATH` | `./workspace` | Workspace root for files and notebooks |
| `DATABASE_URL` | `postgresql://duckbricks:duckbricks@localhost:5432/duckbricks` | PostgreSQL connection string |
| `DUCKLAKE_PG_HOST` | `localhost` | PostgreSQL host for the DuckLake catalog (`postgres` in Compose) |
| `DUCKLAKE_PG_PORT` | `5432` | PostgreSQL port for the DuckLake catalog |
| `DUCKLAKE_PG_DATABASE` | `duckbricks` | PostgreSQL database for the DuckLake catalog |
| `DUCKLAKE_PG_USER` | `duckbricks` | PostgreSQL user for the DuckLake catalog |
| `DUCKLAKE_PG_PASSWORD` | `duckbricks` | PostgreSQL password for the DuckLake catalog |
| `PREFECT_DATABASE_URL` | `prefect` database beside `DATABASE_URL` | Prefect database included in backups |
| `MARIMO_URL` | `/marimo` | Public base path for Marimo |
| `MARIMO_INTERNAL_URL` | `http://localhost:2718` | Internal Marimo server URL |
| `PREFECT_API_URL` | — | Prefect API used by the SDK and worker |
| `PREFECT_INTERNAL_URL` | `http://localhost:4200` | Internal Prefect server URL |
| `PREFECT_EXTERNAL_URL` | `http://localhost:4200` | External Prefect server URL |

Docker Compose supplies container-aware defaults such as `postgres`, `prefect-server`, and
`marimo`. Override them in `.env` when deploying with a different network topology.

## Backup and Restore

Create a **PostgreSQL backup** job under **Jobs → Default jobs**. Backups go to the configured
storage backend, in a folder beside the data path. For example, a data path of
`s3://bucket/duckbricks/` stores them in `s3://bucket/duckbricks-backups/`.

Each backup holds the DuckLake catalog, jobs, schedules, query tabs, Git connections, and Prefect
history. It does not include:

- `.env`. Keep a safe copy: without the storage credentials the backups cannot be read, and without
  the same `DUCKBRICKS_SECRET_KEY` the saved Git connections cannot be decrypted.
- Workspace files.
- Table data, which stays in the configured storage. With local storage, copy the data folder and
  its backups folder to the new computer as well.

### Restore on another computer

1. Stop DuckBricks on the old computer with `docker compose stop`, and leave it stopped. Two
   running copies with separate catalogs would delete or overwrite each other's files.
2. Clone the repository and copy the same `.env` into it.
3. Start only PostgreSQL:

   ```bash
   docker compose up -d --wait postgres
   ```

4. Restore the newest backup. This downloads it, verifies its checksums, and restores every
   database in it:

   ```bash
   docker compose run --rm --no-deps duckbricks python -m app.restore_backup --latest
   ```

5. Start everything:

   ```bash
   docker compose up -d --wait
   ```

To restore an older backup, list them and pass an ID from the list in place of `--latest`:

```bash
docker compose run --rm --no-deps duckbricks python -m app.restore_backup
```

### Restore over existing data

The restore refuses to touch databases that already hold data. To roll an installation back, run
`docker compose stop`, then follow steps 3 to 5 and add `--replace` in step 4. The current
databases are kept under a new name.

After restoring a backup made by a job, Prefect shows that backup run as still running, because it
was running when the database was dumped. It is harmless and can be cancelled in Prefect.

## Health Checks

| Route | Purpose |
|-------|---------|
| `/health/live` | Confirms that the DuckBricks web process can serve requests |
| `/health/ready` | Checks PostgreSQL, DuckLake, Prefect, and Marimo; returns `503` when unavailable |

```bash
curl -f http://localhost:8082/health/live
curl -f http://localhost:8082/health/ready
```

Invalid configuration stops startup immediately. Runtime dependency initialization is retried
three times before the process exits and lets the container restart policy take over.

## Development

```bash
poetry install
poetry run pre-commit install
poetry run pytest            # run tests
poetry run python -m app.main  # run the app locally
```

## Architecture

For system design, component responsibilities, and data flow, see
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md). For UI styling conventions, see
[`docs/DESIGN_SYSTEM.md`](docs/DESIGN_SYSTEM.md). Deferred recommendations from the repository
review are tracked in [`docs/TECHNICAL_REVIEW_BACKLOG.md`](docs/TECHNICAL_REVIEW_BACKLOG.md).

## License

MIT License — see [LICENSE](LICENSE) for details.
