"""Copy a platform database kept in SQLite (before 2026-12-25) into Postgres (DATABASE_URL in backend/.env).

    cd backend && .venv/bin/python -m scripts.sqlite_to_postgres [--sqlite data/platform.db]
                                                                  [--checkpoints data/checkpoints.sqlite]

Refuses to run when the Postgres database already has projects. Copies every table the current schema has (only the
columns both sides have; the rest take their defaults), in an order that keeps the foreign keys happy, then applies
what older versions did at start (a member's old workspace becomes a sandbox, environments move out of deploy_json,
mock-Jira agents get the Jira MCP). Agent checkpoints are copied through LangGraph's own savers, so they keep working.
The SQLite files are only read. Needs langgraph-checkpoint-sqlite for the checkpoints (pip install it if missing).
"""
from __future__ import annotations

import argparse
import asyncio
import sqlite3

import psycopg
import sys
from pathlib import Path

from app.config import BACKEND_DIR, settings
from app.db import _add_jira_mcps, _move_envs_to_table, _servers_to_sandboxes, close_pool, get_conn, init_db

ORDER = ["projects", "members", "servers", "agent_configs", "mcp_servers", "project_tools", "tickets",
         "mock_jira_comments", "threads", "thread_messages", "merge_requests", "mr_notes", "spec_approvals",
         "environments", "release_approvals"]


def copy_tables(src: sqlite3.Connection) -> dict[str, tuple[int, int, int]]:
    """Per table: rows in SQLite, rows in Postgres, rows left out because what they belong to is gone (SQLite only
    enforced foreign keys on the platform's own connections, so rows deleted by hand could leave children)."""
    counts: dict[str, tuple[int, int, int]] = {}
    with get_conn() as conn:
        if conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]:
            sys.exit("Postgres already has projects: nothing copied (empty it first if you mean to copy again)")
        have = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        pg_tables = {r[0] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")}
        missing = pg_tables - set(ORDER) - {t for t in pg_tables if t.startswith("checkpoint")}
        if missing:
            sys.exit(f"Tables without a place in ORDER: {sorted(missing)}")
        for table in ORDER:
            if table not in have:
                continue
            pg_cols = [r[0] for r in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = ? "
                "ORDER BY ordinal_position", (table,))]
            src_cols = {r[1] for r in src.execute(f"PRAGMA table_info({table})")}
            cols = [c for c in pg_cols if c in src_cols]
            rows = src.execute(f"SELECT {', '.join(cols)} FROM {table}").fetchall()
            sql = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})"
            orphans = 0
            for row in rows:
                try:
                    with conn.raw.transaction():  # a savepoint: one orphan does not undo the rest
                        conn.execute(sql, tuple(row))
                except psycopg.errors.ForeignKeyViolation:
                    orphans += 1
            counts[table] = (len(rows), 0, orphans)
        _servers_to_sandboxes(conn)
        _move_envs_to_table(conn)
        _add_jira_mcps(conn)
    with get_conn() as conn:
        for table in counts:
            before, _, orphans = counts[table]
            counts[table] = (before, conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], orphans)
    return counts


async def copy_checkpoints(path: Path) -> int:
    import aiosqlite
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    from app.services import agent_graph

    dst = await agent_graph.checkpointer()
    copied = 0
    async with aiosqlite.connect(str(path)) as sconn:
        src = AsyncSqliteSaver(sconn)
        async for t in src.alist(None):
            conf = t.config["configurable"]
            cfg = {"configurable": {"thread_id": conf["thread_id"], "checkpoint_ns": conf.get("checkpoint_ns", "")}}
            if t.parent_config:
                cfg["configurable"]["checkpoint_id"] = t.parent_config["configurable"]["checkpoint_id"]
            new_cfg = await dst.aput(cfg, t.checkpoint, t.metadata, t.checkpoint["channel_versions"])
            by_task: dict[str, list] = {}
            for task_id, channel, value in t.pending_writes or []:
                by_task.setdefault(task_id, []).append((channel, value))
            for task_id, writes in by_task.items():
                await dst.aput_writes(new_cfg, writes, task_id)
            copied += 1
    await agent_graph.close_checkpointer()
    return copied


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--sqlite", default=str(BACKEND_DIR / "data" / "platform.db"))
    ap.add_argument("--checkpoints", default=str(BACKEND_DIR / "data" / "checkpoints.sqlite"))
    args = ap.parse_args()
    if not Path(args.sqlite).is_file():
        sys.exit(f"No SQLite database at {args.sqlite}")
    if not settings.database_url:
        sys.exit("Set DATABASE_URL in backend/.env first (infra/postgres)")
    init_db()
    src = sqlite3.connect(f"file:{args.sqlite}?mode=ro", uri=True)
    try:
        for table, (before, after, orphans) in copy_tables(src).items():
            note = f"  ({orphans} left out: what they belonged to was deleted)" if orphans else ""
            print(f"{table:20} sqlite {before:5}  postgres {after:5}{note}")
        if Path(args.checkpoints).is_file():
            print(f"checkpoints copied: {asyncio.run(copy_checkpoints(Path(args.checkpoints)))}")
    finally:
        src.close()
        close_pool()


if __name__ == "__main__":
    main()
