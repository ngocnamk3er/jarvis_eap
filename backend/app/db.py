"""The platform's database: Postgres (infra/postgres), reached with DATABASE_URL.

get_conn() gives a connection from a pool, committed when the block ends (rolled back on an error). Its execute()
takes the SQL as the code has always written it, with ? placeholders, and returns a cursor whose rows work both as
tuples (row[0], `a, b = row`) and as mappings (row["name"], dict(row)).
"""
from __future__ import annotations

import functools
import json
import re
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator, Sequence

import psycopg
from psycopg_pool import ConnectionPool

from app.config import settings

DEFAULT_MOCK_STATUS_MAP: dict[str, str] = {
    "PO": "Backlog",
    "PM": "Backlog",
    "BA": "Spec",
    "DEV": "In Progress",
    "REVIEWER": "In Review",
    "TESTER": "In QA",
    "DEVOPS": "Ready for Release",
    "PENTEST": "In QA",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


class Row(tuple):
    """One result row: a tuple that also answers row["column"], keys() and dict(row)."""

    def __new__(cls, values: Sequence[Any], index: dict[str, int]) -> "Row":
        row = super().__new__(cls, values)
        row._index = index
        return row

    def __getitem__(self, key: Any) -> Any:  # type: ignore[override]
        if isinstance(key, str):
            return tuple.__getitem__(self, self._index[key])
        return tuple.__getitem__(self, key)

    def keys(self) -> list[str]:
        return list(self._index)


def _rows(cursor: psycopg.Cursor) -> Any:
    index = {c.name: i for i, c in enumerate(cursor.description or [])}
    return lambda values: Row(values, index)


@functools.lru_cache(maxsize=1024)
def _pg_sql(sql: str) -> str:
    """? placeholders (outside quoted strings) become %s; a literal % becomes %%."""
    out, quote = [], ""
    for ch in sql:
        if quote:
            out.append("%%" if ch == "%" else ch)
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
            out.append(ch)
        elif ch == "?":
            out.append("%s")
        else:
            out.append("%%" if ch == "%" else ch)
    return "".join(out)


class Conn:
    """A pooled Postgres connection with the execute() the code uses."""

    def __init__(self, raw: psycopg.Connection) -> None:
        self.raw = raw

    def execute(self, sql: str, params: Sequence[Any] = ()) -> psycopg.Cursor:
        cur = self.raw.cursor(row_factory=_rows)
        if params:
            # booleans go into INTEGER columns as 0/1, as they always have
            cur.execute(_pg_sql(sql), [int(p) if isinstance(p, bool) else p for p in params])
        else:
            cur.execute(sql)
        return cur


_pool: ConnectionPool | None = None
_pool_lock = threading.Lock()


def pool() -> ConnectionPool:
    global _pool
    with _pool_lock:
        if _pool is None:
            if not settings.database_url:
                raise RuntimeError("DATABASE_URL is not set (backend/.env; the database is infra/postgres)")
            _pool = ConnectionPool(settings.database_url, min_size=1, max_size=10, open=True,
                                   kwargs={"autocommit": False}, name="jarvis")
        return _pool


def close_pool() -> None:
    """Close the pool (shutdown; tests switch databases)."""
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None


@contextmanager
def get_conn() -> Iterator[Conn]:
    with pool().connection() as raw:  # commits at the end of the block, rolls back on an exception
        yield Conn(raw)


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    key TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    jira_mode TEXT NOT NULL DEFAULT 'mock',
    jira_base_url TEXT NOT NULL DEFAULT '',
    jira_email TEXT NOT NULL DEFAULT '',
    jira_api_token TEXT NOT NULL DEFAULT '',
    jira_project_key TEXT NOT NULL DEFAULT '',
    jira_status_map_json TEXT NOT NULL DEFAULT '{}',
    git_mode TEXT NOT NULL DEFAULT 'none',
    git_base_url TEXT NOT NULL DEFAULT '',
    git_project_path TEXT NOT NULL DEFAULT '',
    git_token TEXT NOT NULL DEFAULT '',
    git_default_branch TEXT NOT NULL DEFAULT 'main',
    deploy_json TEXT NOT NULL DEFAULT '',
    template TEXT NOT NULL DEFAULT '',        -- app.project_templates id
    target_url TEXT NOT NULL DEFAULT '',      -- PV: the product under verification
    scope_json TEXT NOT NULL DEFAULT '[]'     -- PV: hosts the agents may reach
);

CREATE TABLE IF NOT EXISTS members (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    role TEXT NOT NULL,
    is_maintainer INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS servers (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    scope TEXT NOT NULL,
    env_tier TEXT NOT NULL,
    owner_member_id TEXT,
    exec_mode TEXT NOT NULL DEFAULT 'sandbox',
    host TEXT NOT NULL DEFAULT '127.0.0.1',
    port INTEGER NOT NULL DEFAULT 22,
    username TEXT NOT NULL DEFAULT 'ubuntu',
    ssh_key_path TEXT NOT NULL DEFAULT '',
    docker_container TEXT NOT NULL DEFAULT '',
    work_dir TEXT NOT NULL DEFAULT '.',
    runtime_stack TEXT NOT NULL DEFAULT 'Docker Compose / K8s',
    read_only INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'online'
);

CREATE TABLE IF NOT EXISTS agent_configs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    member_id TEXT NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    display_name TEXT NOT NULL,
    model TEXT NOT NULL,
    system_prompt TEXT NOT NULL,
    default_server_id TEXT
);

CREATE TABLE IF NOT EXISTS mcp_servers (
    id TEXT PRIMARY KEY,
    member_id TEXT NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    transport TEXT NOT NULL DEFAULT 'http',
    url TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    headers_json TEXT NOT NULL DEFAULT '{}',
    discovered_tools_json TEXT NOT NULL DEFAULT '[]',
    allowed_tools_json TEXT NOT NULL DEFAULT '[]',  -- empty: every tool the server lists; else only these
    tool_schemas_json TEXT NOT NULL DEFAULT '[]'    -- tools/list result: name, description, inputSchema
);

CREATE TABLE IF NOT EXISTS tickets (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    jira_key TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL DEFAULT 'backlog',
    priority TEXT NOT NULL DEFAULT 'High',
    active_role TEXT NOT NULL DEFAULT 'PO',
    created_at TEXT NOT NULL
);

-- Mock Jira only: comments on issues stored in `tickets`.
CREATE TABLE IF NOT EXISTS mock_jira_comments (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    issue_key TEXT NOT NULL,
    author TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- A project workspace has one thread per Jira issue plus the project thread ('_project').
CREATE TABLE IF NOT EXISTS threads (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    thread_key TEXT NOT NULL,
    active_role TEXT NOT NULL DEFAULT 'PO',
    updated_at TEXT NOT NULL,
    pending_handoff_json TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (project_id, thread_key)
);

-- The orchestrator of a ticket (services/orchestrator.py): an agent that runs the ticket by delegating to the role
-- agents. It sleeps between turns; waiting_json says what wakes it (CI result, merge, deploy, a person's answer).
CREATE TABLE IF NOT EXISTS orchestrations (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    thread_key TEXT NOT NULL,
    state TEXT NOT NULL,
    waiting_json TEXT NOT NULL DEFAULT '{}',
    turns INTEGER NOT NULL DEFAULT 0,
    delegations INTEGER NOT NULL DEFAULT 0,
    started_by TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project_id, thread_key)
);

CREATE TABLE IF NOT EXISTS thread_messages (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    thread_key TEXT NOT NULL,
    sender_type TEXT NOT NULL,
    sender_name TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    tool_calls_json TEXT NOT NULL DEFAULT '[]',
    target_server_id TEXT,
    created_at TEXT NOT NULL,
    thinking TEXT NOT NULL DEFAULT ''  -- an agent's thinking during the turn (services/thinking.py)
);
CREATE INDEX IF NOT EXISTS idx_thread_messages ON thread_messages (project_id, thread_key, created_at);

-- Merge requests: the platform's record of the MRs it opened in GitLab (for sync).
CREATE TABLE IF NOT EXISTS merge_requests (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    iid INTEGER NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    source_branch TEXT NOT NULL,
    target_branch TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    issue_key TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'opened',
    url TEXT NOT NULL DEFAULT '',
    merged_by TEXT NOT NULL DEFAULT '',
    pipeline_sha TEXT NOT NULL DEFAULT '',
    pipeline_status TEXT NOT NULL DEFAULT 'none',
    pipeline_log TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project_id, iid)
);

-- Deploy environments of a project, in pipeline order. Each one is an overlay in the GitOps repository
-- (overlays/<name>, which the ArgoCD ApplicationSet turns into an app); this table holds how versions reach it.
CREATE TABLE IF NOT EXISTS environments (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    url TEXT NOT NULL DEFAULT '',
    node_port INTEGER,
    replicas INTEGER NOT NULL DEFAULT 1,
    promote_from TEXT NOT NULL DEFAULT '',   -- '' = deployed by CI after every merge (auto_deploy)
    auto_deploy INTEGER NOT NULL DEFAULT 0,
    qa INTEGER NOT NULL DEFAULT 0,           -- TESTER verifies merged work here
    protected INTEGER NOT NULL DEFAULT 0,    -- a release needs an approval by one of approver_roles
    approver_roles_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    PRIMARY KEY (project_id, name)
);

-- Builds of the platform's own CI (services/builder.py): mr (test a merge request head), ci (test, build, deploy a
-- merge), release (one environment's version to another). number counts per project.
CREATE TABLE IF NOT EXISTS builds (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    number INTEGER NOT NULL,
    kind TEXT NOT NULL,
    ref TEXT NOT NULL DEFAULT '',
    sha TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'queued',    -- queued | running | success | failed
    detail TEXT NOT NULL DEFAULT '',
    log TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    UNIQUE (project_id, number)
);

-- A person's approval to release one version to one protected environment; used once, expires.
CREATE TABLE IF NOT EXISTS release_approvals (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    env TEXT NOT NULL,
    version TEXT NOT NULL,
    member_id TEXT NOT NULL,
    member_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS mr_notes (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    iid INTEGER NOT NULL,
    author TEXT NOT NULL,
    body TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'comment',
    created_at TEXT NOT NULL
);

-- The tools a project was created with (app.project_templates): one per template slot. MCP tools are given to the
-- agents of the roles in roles_json. Fixed for the project's life; only the credentials (headers_json) change.
CREATE TABLE IF NOT EXISTS project_tools (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    slot TEXT NOT NULL,
    provider TEXT NOT NULL,
    kind TEXT NOT NULL,                              -- builtin | mcp
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    roles_json TEXT NOT NULL DEFAULT '[]',
    config_json TEXT NOT NULL DEFAULT '{}',          -- the non-secret fields the creator filled in
    headers_json TEXT NOT NULL DEFAULT '{}',
    discovered_tools_json TEXT NOT NULL DEFAULT '[]',
    allowed_tools_json TEXT NOT NULL DEFAULT '[]',   -- empty: every tool the server lists, minus blocked
    blocked_tools_json TEXT NOT NULL DEFAULT '[]',
    tool_schemas_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    UNIQUE (project_id, slot)
);
"""

PROJECT_THREAD = "_project"


# Jenkins MCP Server plugin: the tools that only read. Its other tools (triggerBuild, cancelBuild, updateBuild,
# rebuildBuild, replayBuild, createPipeline, scanMultibranchPipeline) change Jenkins, and createPipeline runs arbitrary
# pipeline code on a Jenkins that holds the host's docker socket. getSystemLog can carry secrets.
JENKINS_READ_TOOLS = [
    "getJob", "getJobs", "getBuild", "getBuildLog", "searchBuildLog", "getTestResults", "getFlakyFailures",
    "getJobScm", "getBuildScm", "getBuildChangeSets", "findJobsWithScmUrl", "getStatus", "whoAmI",
]


# Playwright MCP (Microsoft, @playwright/mcp) runs as a local HTTP service. Its tools that reach the host are left
# out: browser_run_code_unsafe runs arbitrary code in the server's Node process; browser_file_upload / browser_drop
# read local files.
PLAYWRIGHT_BLOCKED_TOOLS = ["browser_run_code_unsafe", "browser_file_upload", "browser_drop"]


def _servers_to_sandboxes(conn: Conn) -> None:
    """Agents run only in sandboxes (2026-12-25). A member's workspace that was a folder on this machine (local), an
    ssh host or a docker container becomes that member's sandbox, under the same server id so agents and chat
    history keep pointing at it; the sandbox is made on first use and clones the project from GitLab. Rows without an
    owner (the old shared environments) stay retired. Projects whose code is not in GitLab are left alone."""
    from app.services.sandbox import sandbox_name

    for (sid,) in conn.execute(
            "SELECT s.id FROM servers s JOIN projects p ON p.id = s.project_id WHERE s.exec_mode != 'sandbox' "
            "AND s.owner_member_id IS NOT NULL AND s.owner_member_id != '' AND p.git_mode IN ('gitlab', 'none')"
    ).fetchall():
        conn.execute(
            "UPDATE servers SET exec_mode = 'sandbox', host = ?, port = 0, username = 'sandbox', ssh_key_path = '', "
            "docker_container = '', work_dir = '/workspace/repo', runtime_stack = 'Sandbox', "
            "status = 'configured' WHERE id = ?", (sandbox_name({"id": sid}), sid))


def _move_envs_to_table(conn: Conn) -> None:
    """Environments used to be a fixed list in deploy_json (dev → staging → production). They become rows that
    people add and remove; the old list maps to: the first one deployed by CI and used for QA, each next one
    released from the one before, production protected (Tech Lead or PO approves)."""
    for pid, raw in conn.execute("SELECT id, deploy_json FROM projects WHERE deploy_json != ''").fetchall():
        try:
            cfg = json.loads(raw)
        except json.JSONDecodeError:
            continue
        envs = cfg.pop("envs", None)
        if envs is None:
            continue
        if not conn.execute("SELECT 1 FROM environments WHERE project_id = ?", (pid,)).fetchone():
            prev = ""
            for i, e in enumerate(envs):
                port = re.search(r":(\d{5})\b", e.get("url", ""))
                prod = e["name"] == "production"
                conn.execute(
                    "INSERT INTO environments (project_id, name, position, url, node_port, replicas, promote_from, "
                    "auto_deploy, qa, protected, approver_roles_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (pid, e["name"], i, e.get("url", ""), int(port.group(1)) if port else None, 2 if prod else 1,
                     prev, int(i == 0), int(i == 0), int(prod), json.dumps(["TECH_LEAD", "PO"] if prod else []),
                     now_iso()))
                prev = e["name"]
        conn.execute("UPDATE projects SET deploy_json = ? WHERE id = ?", (json.dumps(cfg), pid))
    # Releases go through the platform's own `release` tool, never through Jenkins' triggerBuild.
    for mid, allowed in conn.execute(
            "SELECT id, allowed_tools_json FROM mcp_servers WHERE allowed_tools_json LIKE '%\"triggerBuild\"%'").fetchall():
        conn.execute("UPDATE mcp_servers SET allowed_tools_json = ? WHERE id = ?",
                     (json.dumps([t for t in json.loads(allowed) if t != "triggerBuild"]), mid))


def add_jira_mcp(conn: Conn, member_id: str) -> None:
    """Agents work Jira through MCP. A mock-Jira project gets the platform's own mock Jira MCP server; switching to
    a real Jira Cloud means pointing this preset at https://mcp.atlassian.com/v1/mcp with the bot's credentials."""
    from app.api.mock_jira_mcp import TOOLS  # the mock server's own tool list

    row = conn.execute(
        "SELECT m.project_id, a.display_name FROM members m LEFT JOIN agent_configs a ON a.member_id = m.id "
        "WHERE m.id = ?", (member_id,)).fetchone()
    if not row or conn.execute("SELECT 1 FROM mcp_servers WHERE member_id = ? AND name = 'Jira MCP'", (member_id,)).fetchone():
        return
    url = f"{settings.jira_mcp_url.rstrip('/')}/mcp/jira/{row[0]}"
    conn.execute(
        """INSERT INTO mcp_servers (id, member_id, name, category, transport, url, description, enabled, headers_json,
                                    discovered_tools_json, allowed_tools_json, tool_schemas_json)
           VALUES (?, ?, 'Jira MCP', 'Tickets', 'http', ?, ?, 1, ?, ?, '[]', ?)""",
        (new_id("mcp"), member_id, url, "The project's Jira (mock Jira MCP; same tool names as Atlassian Rovo MCP)",
         json.dumps({"X-Jira-User": row[1] or "jarvis-bot"}), json.dumps([t["name"] for t in TOOLS]), json.dumps(TOOLS)),
    )


def _point_jira_mcps(conn: Conn) -> None:
    """Agents' mock Jira MCPs go to the Jira MCP server (settings.jira_mcp_url): those made when it lived inside the
    backend, or at another address, are moved there."""
    base = settings.jira_mcp_url.rstrip("/")
    for mid, url in conn.execute("SELECT id, url FROM mcp_servers WHERE url LIKE '%/mcp/jira/%'").fetchall():
        moved = base + url[url.index("/mcp/jira/"):]
        if moved != url:
            conn.execute("UPDATE mcp_servers SET url = ? WHERE id = ?", (moved, mid))


def _add_jira_mcps(conn: Conn) -> None:
    for (mid,) in conn.execute(
        "SELECT m.id FROM members m JOIN projects p ON p.id = m.project_id WHERE p.jira_mode = 'mock' "
        "AND EXISTS (SELECT 1 FROM agent_configs a WHERE a.member_id = m.id)"  # MCPs are tools for an agent
    ).fetchall():
        add_jira_mcp(conn, mid)


def init_db() -> None:
    """Create or upgrade the schema. A new platform starts without projects: they are made from a template."""
    with get_conn() as conn:
        conn.execute(SCHEMA_SQL)
        # added 2026-12-29: the agent's thinking, kept with its message
        conn.execute("ALTER TABLE thread_messages ADD COLUMN IF NOT EXISTS thinking TEXT NOT NULL DEFAULT ''")
        _point_jira_mcps(conn)
        # sandboxes run on the default runtime since 2026-12-28, no longer in Kata VMs
        conn.execute("UPDATE servers SET runtime_stack = 'Sandbox' WHERE runtime_stack = 'Kata sandbox'")

