# Postgres: the platform's database

One container, `jarvis-postgres` (`postgres:16-alpine`), on `127.0.0.1:5433` only, data in the volume
`jarvis-pgdata`, `restart: unless-stopped`. It holds everything the platform knows that is not in GitLab, Jenkins or
ArgoCD: projects and their tools (tokens included), members and agents, MCP servers, the mock Jira's tickets and
comments, threads and chat, merge-request notes, environments and release approvals, spec approvals, and the agents'
LangGraph checkpoints.

| Database | Used by |
|---|---|
| `jarvis` | the backend (`:8000`) and the mock Jira MCP server (`:8011`) |
| `jarvis_test` | the backend's tests only (see below) |

## Start

```bash
cd infra/postgres
[ -f .env ] || (umask 077; echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)" > .env)   # once
docker compose up -d
```

Then in `backend/.env` (`backend/.env.example` has the line):

```
DATABASE_URL=postgresql://jarvis:<POSTGRES_PASSWORD>@127.0.0.1:5433/jarvis
```

The backend makes the tables itself when it starts (`init_db` in `backend/app/db.py`); the LangGraph checkpointer
makes its own (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`). There are no
migration files: the schema in `db.py` is the current one. Without `DATABASE_URL` the backend stops with
"DATABASE_URL is not set".

## How the backend uses it

- `backend/app/db.py`: a psycopg pool (1–10 connections). `get_conn()` commits when its block ends and rolls back on an
  error. Queries keep the `?` placeholders (turned into `%s`), and rows read both as tuples and by column name.
- `backend/app/services/agent_graph.py`: `AsyncPostgresSaver`, one connection per event loop. One thread per
  `<project>:<thread>:<role>`; after each run only the latest checkpoint is kept (`aprune(keep_latest)`), so the
  checkpoint tables stay small.
- The platform has no "delete project": a project whose creation fails is removed again; anything else is removed
  by hand (as SHOP was on 2026-12-25).

## Tests

The backend's tests use `<database>_test` (here `jarvis_test`, or `TEST_DATABASE_URL`) on the same server, made again
at each run and emptied before each test. A name that does not end in `_test` stops the run: the tests never touch
`jarvis`. Postgres must be running for `pytest`.

## Look inside

```bash
docker exec -it jarvis-postgres psql -U jarvis -d jarvis
docker exec jarvis-postgres pg_isready -U jarvis                       # accepting connections
docker exec jarvis-postgres psql -U jarvis -d jarvis -c '\dt'          # the tables
docker exec jarvis-postgres psql -U jarvis -d jarvis -c "select pg_size_pretty(pg_database_size('jarvis'))"
```

Tokens are stored as plain text (`projects.git_token`, `projects.jira_api_token`, `project_tools.headers_json`,
`mcp_servers.headers_json`): do not paste query output anywhere.

## Backup and restore

`infra/backup/backup-data.sh` takes a `pg_dump` (`data/platform.pgdump`, checkpoints included) while the backend
runs, encrypts it with the rest of `backend/data` and pushes it to the GitHub branch `backup-data`.

By hand:

```bash
docker exec jarvis-postgres pg_dump -U jarvis -Fc jarvis > platform.pgdump              # dump
# restore into an empty database (stop the backend and the Jira MCP server first)
docker exec jarvis-postgres dropdb -U jarvis jarvis
docker exec jarvis-postgres createdb -U jarvis jarvis
docker exec -i jarvis-postgres pg_restore -U jarvis -d jarvis --no-owner < platform.pgdump
```

`dropdb` deletes everything in `jarvis`: take a dump first. Removing the volume (`docker compose down -v`) does the
same.
