from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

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


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(settings.db_file, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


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
    git_mode TEXT NOT NULL DEFAULT 'local',
    git_base_url TEXT NOT NULL DEFAULT '',
    git_project_path TEXT NOT NULL DEFAULT '',
    git_token TEXT NOT NULL DEFAULT '',
    git_default_branch TEXT NOT NULL DEFAULT 'main',
    ci_command TEXT NOT NULL DEFAULT 'python3 -m pytest -q'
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
    exec_mode TEXT NOT NULL DEFAULT 'local',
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

CREATE TABLE IF NOT EXISTS ticket_messages (
    id TEXT PRIMARY KEY,
    ticket_id TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    sender_type TEXT NOT NULL,
    sender_name TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    tool_calls_json TEXT NOT NULL DEFAULT '[]',
    target_server_id TEXT,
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
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_thread_messages ON thread_messages (project_id, thread_key, created_at);

-- Merge requests: the store in local git mode, the platform's record (for sync) in gitlab mode.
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

-- Git over HTTP (app.git_http): one token per member and project, written into that member's sandbox.
CREATE TABLE IF NOT EXISTS git_tokens (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    member_id TEXT NOT NULL REFERENCES members(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (project_id, member_id)
);

-- A Tech Lead's approval of the docs/spec part of a merge request, for one head commit: a new push needs a new approval.
CREATE TABLE IF NOT EXISTS spec_approvals (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    iid INTEGER NOT NULL,
    sha TEXT NOT NULL,
    member_id TEXT NOT NULL,
    member_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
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


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring a database created by an older version up to the project-workspace schema."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(projects)").fetchall()}
    for col, ddl in [
        ("jira_mode", "TEXT NOT NULL DEFAULT 'mock'"),
        ("jira_base_url", "TEXT NOT NULL DEFAULT ''"),
        ("jira_email", "TEXT NOT NULL DEFAULT ''"),
        ("jira_api_token", "TEXT NOT NULL DEFAULT ''"),
        ("jira_project_key", "TEXT NOT NULL DEFAULT ''"),
        ("jira_status_map_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("git_mode", "TEXT NOT NULL DEFAULT 'local'"),
        ("git_base_url", "TEXT NOT NULL DEFAULT ''"),
        ("git_project_path", "TEXT NOT NULL DEFAULT ''"),
        ("git_token", "TEXT NOT NULL DEFAULT ''"),
        ("git_default_branch", "TEXT NOT NULL DEFAULT 'main'"),
        ("ci_command", "TEXT NOT NULL DEFAULT 'python3 -m pytest -q'"),
        ("deploy_json", "TEXT NOT NULL DEFAULT ''"),
        ("template", "TEXT NOT NULL DEFAULT ''"),        # app.project_templates id; '' for older projects
        ("target_url", "TEXT NOT NULL DEFAULT ''"),      # PV: the product under verification
        ("scope_json", "TEXT NOT NULL DEFAULT '[]'"),    # PV: hosts the agents may reach
    ]:
        if col not in cols:
            conn.execute(f"ALTER TABLE projects ADD COLUMN {col} {ddl}")
    mcp_cols = {r[1] for r in conn.execute("PRAGMA table_info(mcp_servers)").fetchall()}
    if "allowed_tools_json" not in mcp_cols:
        conn.execute("ALTER TABLE mcp_servers ADD COLUMN allowed_tools_json TEXT NOT NULL DEFAULT '[]'")
    if "tool_schemas_json" not in mcp_cols:
        conn.execute("ALTER TABLE mcp_servers ADD COLUMN tool_schemas_json TEXT NOT NULL DEFAULT '[]'")
    member_cols = {r[1] for r in conn.execute("PRAGMA table_info(members)").fetchall()}
    if "is_maintainer" not in member_cols:
        conn.execute("ALTER TABLE members ADD COLUMN is_maintainer INTEGER NOT NULL DEFAULT 0")
    thread_cols = {r[1] for r in conn.execute("PRAGMA table_info(threads)").fetchall()}
    if "pending_handoff_json" not in thread_cols:
        conn.execute("ALTER TABLE threads ADD COLUMN pending_handoff_json TEXT NOT NULL DEFAULT ''")
    conn.execute("UPDATE projects SET jira_project_key = key WHERE jira_project_key = ''")
    conn.execute(
        "UPDATE projects SET jira_status_map_json = ? WHERE jira_mode = 'mock' AND jira_status_map_json = '{}'",
        (json.dumps(DEFAULT_MOCK_STATUS_MAP),),
    )

    for pid, raw in conn.execute("SELECT id, jira_status_map_json FROM projects WHERE jira_mode = 'mock'").fetchall():
        smap = json.loads(raw or "{}")
        if "REVIEWER" not in smap:
            smap["REVIEWER"] = DEFAULT_MOCK_STATUS_MAP["REVIEWER"]
            conn.execute("UPDATE projects SET jira_status_map_json = ? WHERE id = ?", (json.dumps(smap), pid))
    _add_demo_reviewer(conn)
    # The simulated "GitHub / GitLab MCP" presets are replaced by the project's code host (mr_* tools).
    conn.execute("DELETE FROM mcp_servers WHERE name = 'GitHub / GitLab MCP' AND url = ''")
    _add_jenkins_mcp(conn)
    _add_jira_mcps(conn)
    _add_playwright_mcp(conn)
    _add_penpot_mcp(conn)
    _add_spec_tools(conn)
    _add_tech_lead(conn)
    _add_deploy_pipeline(conn)
    _move_envs_to_table(conn)

    # Per-ticket chat history (ticket_messages) becomes per-issue threads.
    if conn.execute("SELECT COUNT(*) FROM thread_messages").fetchone()[0] == 0:
        conn.execute(
            """INSERT INTO thread_messages (id, project_id, thread_key, sender_type, sender_name, role,
                                            content, tool_calls_json, target_server_id, created_at)
               SELECT m.id, t.project_id, t.jira_key, m.sender_type, m.sender_name, m.role,
                      m.content, m.tool_calls_json, m.target_server_id, m.created_at
               FROM ticket_messages m JOIN tickets t ON t.id = m.ticket_id"""
        )
        conn.execute(
            """INSERT OR IGNORE INTO threads (project_id, thread_key, active_role, updated_at)
               SELECT t.project_id, t.jira_key, t.active_role, MAX(m.created_at)
               FROM ticket_messages m JOIN tickets t ON t.id = m.ticket_id
               GROUP BY t.project_id, t.jira_key"""
        )


REVIEWER_PROMPT = (
    "You are the Code Reviewer Agent. Review merge requests for the tech lead: read the diff and the CI result, "
    "check the change against the ticket's acceptance criteria, and look for bugs, missing tests and risky changes. "
    "Give one verdict with mr_review: approve, or request_changes with concrete, numbered fixes. "
    "You never merge: a human maintainer does. If you request changes, hand the ticket back to DEV."
)


# Jenkins MCP Server plugin: the tools that only read. Its other tools (triggerBuild, cancelBuild, updateBuild,
# rebuildBuild, replayBuild, createPipeline, scanMultibranchPipeline) change Jenkins, and createPipeline runs arbitrary
# pipeline code on a Jenkins that holds the host's docker socket. getSystemLog can carry secrets.
JENKINS_READ_TOOLS = [
    "getJob", "getJobs", "getBuild", "getBuildLog", "searchBuildLog", "getTestResults", "getFlakyFailures",
    "getJobScm", "getBuildScm", "getBuildChangeSets", "findJobsWithScmUrl", "getStatus", "whoAmI",
]
JENKINS_MCP_URL = "http://localhost:8080/mcp-server/mcp"


# Playwright MCP (Microsoft, @playwright/mcp) runs as a local HTTP service. Its tools that reach the host are left
# out: browser_run_code_unsafe runs arbitrary code in the server's Node process; browser_file_upload / browser_drop
# read local files.
PLAYWRIGHT_MCP_URL = "http://127.0.0.1:8931/mcp"
PLAYWRIGHT_BLOCKED_TOOLS = ["browser_run_code_unsafe", "browser_file_upload", "browser_drop"]


def _add_playwright_mcp(conn: sqlite3.Connection) -> None:
    """Demo TESTER: the real Playwright MCP instead of the old simulated preset. Tools are filled in by discovery."""
    if not conn.execute("SELECT 1 FROM members WHERE id = 'mem_tester'").fetchone():
        return
    conn.execute("DELETE FROM mcp_servers WHERE member_id = 'mem_tester' AND name = 'Playwright E2E MCP' AND url = ''")
    if conn.execute("SELECT 1 FROM mcp_servers WHERE member_id = 'mem_tester' AND name = 'Playwright MCP'").fetchone():
        return
    conn.execute(
        """INSERT INTO mcp_servers (id, member_id, name, category, transport, url, description, enabled, headers_json,
                                    discovered_tools_json, allowed_tools_json, tool_schemas_json)
           VALUES (?, 'mem_tester', 'Playwright MCP', 'QA', 'http', ?, ?, 1, '{}', '[]', '[]', '[]')""",
        (new_id("mcp"), PLAYWRIGHT_MCP_URL,
         "Drive a real browser: open pages, read the page snapshot, click/type, take screenshots"),
    )


PENPOT_MCP_URL = "http://127.0.0.1:4401/mcp"


def _add_penpot_mcp(conn: sqlite3.Connection) -> None:
    """Demo BA: the real Penpot MCP (self-hosted Penpot, infra/penpot) instead of the simulated Figma/Penpot presets.

    Penpot's MCP runs each call inside an open Penpot tab (the bridge keeps one open). It needs the bot's MCP key as
    ?userToken=, set once through Agent Studio's auth ("query") so it is stored like any other credential."""
    if not conn.execute("SELECT 1 FROM members WHERE id = 'mem_ba'").fetchone():
        return
    conn.execute("DELETE FROM mcp_servers WHERE member_id = 'mem_ba' AND name IN ('Figma MCP', 'Penpot MCP') AND url = ''")
    if conn.execute("SELECT 1 FROM mcp_servers WHERE member_id = 'mem_ba' AND name = 'Penpot MCP'").fetchone():
        return
    conn.execute(
        """INSERT INTO mcp_servers (id, member_id, name, category, transport, url, description, enabled, headers_json,
                                    discovered_tools_json, allowed_tools_json, tool_schemas_json)
           VALUES (?, 'mem_ba', 'Penpot MCP', 'Design', 'http', ?, ?, 1, '{}', '[]', '[]', '[]')""",
        (new_id("mcp"), PENPOT_MCP_URL,
         "Draw and read wireframes in the project's Penpot file (self-hosted Penpot, official MCP)"),
    )


MERMAID_MCP_URL = "http://127.0.0.1:1122/mcp"
DRAWIO_MCP_URL = "http://127.0.0.1:3001/mcp"


def _add_tech_lead(conn: sqlite3.Connection) -> None:
    """Demo project: a Tech Lead (a person, no agent) who approves every change to docs/spec before it is merged."""
    if not conn.execute("SELECT 1 FROM projects WHERE id = 'proj_pay_core'").fetchone():
        return
    if not conn.execute("SELECT 1 FROM members WHERE id = 'mem_techlead'").fetchone():
        conn.execute(
            "INSERT INTO members (id, project_id, name, email, role, is_maintainer) "
            "VALUES ('mem_techlead', 'proj_pay_core', 'Hai Dang', 'hai@company.com', 'TECH_LEAD', 0)"
        )


def _add_spec_tools(conn: sqlite3.Connection) -> None:
    """Demo BA + DEV: the Mermaid and draw.io MCPs (infra/spec-mcp) for diagrams in docs/spec, and a BA workspace of
    its own (it used to share the DEV workspace, where its spec branches would collide with DEV's work)."""
    ws = settings.db_file.parent.resolve() / "workspaces"
    conn.execute("UPDATE servers SET work_dir = ? WHERE id = 'srv_u_linh' AND work_dir = ?",
                 (str(ws / "ba-linh"), str(ws / "srv-nam-dev")))
    env = settings.db_file.parent.resolve().parent.parent / "infra" / "spec-mcp" / ".env"
    token = ""
    if env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith("DRAWIO_MCP_TOKEN="):
                token = line.split("=", 1)[1].strip()
    presets = [
        ("Mermaid MCP", MERMAID_MCP_URL, {}, ["generate_mermaid_diagram"],
         "Render a Mermaid diagram to an image to check it (self-hosted mcp-mermaid, infra/spec-mcp)"),
        ("draw.io MCP", DRAWIO_MCP_URL, {"Authorization": f"Bearer {token}"} if token else {},
         ["create_diagram", "search_shapes", "get_drawio_reference"],
         "Make editable .drawio diagrams from Mermaid or draw.io XML (self-hosted jgraph/drawio-mcp, infra/spec-mcp)"),
    ]
    for member in ("mem_ba", "mem_dev"):
        if not conn.execute("SELECT 1 FROM members WHERE id = ?", (member,)).fetchone():
            continue
        for name, url, headers, allowed, desc in presets:
            if conn.execute("SELECT 1 FROM mcp_servers WHERE member_id = ? AND name = ?", (member, name)).fetchone():
                continue
            conn.execute(
                """INSERT INTO mcp_servers (id, member_id, name, category, transport, url, description, enabled,
                                            headers_json, discovered_tools_json, allowed_tools_json, tool_schemas_json)
                   VALUES (?, ?, ?, 'Design', 'http', ?, ?, 1, ?, '[]', ?, '[]')""",
                (new_id("mcp"), member, name, url, desc, json.dumps(headers), json.dumps(allowed)),
            )


DEMO_DEPLOY = {
    "jenkins_url": "http://localhost:8080",
    "ci_job": "pay-core-ci",
    "promote_job": "pay-core-promote",
    "argocd_url": "https://192.168.77.2:30443",
    "gitops_repo": "data/remotes/pay-core-deploy.git",
    # New environments: overlays/<name> deploys to namespace <namespace_prefix><name> on the next free NodePort.
    "namespace_prefix": "pay-",
    "env_url_template": "http://192.168.77.2:{node_port}",
    "node_ports": [30081, 30099],
    "envs": [  # moved into the environments table by _move_envs_to_table
        {"name": "dev", "url": "http://192.168.77.2:30081"},
        {"name": "staging", "url": "http://192.168.77.2:30082"},
        {"name": "production", "url": "http://192.168.77.2:30083"},
    ],
}


def _add_deploy_pipeline(conn: sqlite3.Connection) -> None:
    """Demo project: Jenkins (CI + promote jobs) and ArgoCD on the pay-mvp cluster, set up by infra/deploy.

    Only when that setup exists on this machine (its GitOps repository); tests and fresh installs stay without."""
    gitops = settings.db_file.parent / "remotes" / "pay-core-deploy.git"
    row = conn.execute("SELECT deploy_json FROM projects WHERE id = 'proj_pay_core'").fetchone()
    if not row or row[0] or not gitops.is_dir():
        return
    conn.execute("UPDATE projects SET deploy_json = ? WHERE id = 'proj_pay_core'", (json.dumps(DEMO_DEPLOY),))
    # STAGING/PRODUCTION are no longer reached over SSH: the DEVOPS agent releases through Jenkins and checks the
    # environments over HTTP from a local ops console.
    ops = settings.db_file.parent.resolve() / "workspaces" / "ops"
    ops.mkdir(parents=True, exist_ok=True)
    for sid, name in (("srv_env_staging", "STAGING ops console"), ("srv_env_prod", "PRODUCTION ops console")):
        conn.execute("UPDATE servers SET name = ?, exec_mode = 'local', host = '127.0.0.1', work_dir = ?, "
                     "runtime_stack = 'Jenkins + ArgoCD (pay-mvp)', status = 'online' WHERE id = ?", (name, str(ops), sid))


def _move_envs_to_table(conn: sqlite3.Connection) -> None:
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
        if pid == "proj_pay_core":
            for k in ("namespace_prefix", "env_url_template", "node_ports"):
                cfg.setdefault(k, DEMO_DEPLOY[k])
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


def add_jira_mcp(conn: sqlite3.Connection, member_id: str) -> None:
    """Agents work Jira through MCP. A mock-Jira project gets the platform's own mock Jira MCP server; switching to
    a real Jira Cloud means pointing this preset at https://mcp.atlassian.com/v1/mcp with the bot's credentials."""
    from app.api.mock_jira_mcp import TOOLS  # the mock server's own tool list

    row = conn.execute(
        "SELECT m.project_id, a.display_name FROM members m LEFT JOIN agent_configs a ON a.member_id = m.id "
        "WHERE m.id = ?", (member_id,)).fetchone()
    if not row or conn.execute("SELECT 1 FROM mcp_servers WHERE member_id = ? AND name = 'Jira MCP'", (member_id,)).fetchone():
        return
    url = f"{settings.platform_base_url.rstrip('/')}/mcp/jira/{row[0]}"
    conn.execute(
        """INSERT INTO mcp_servers (id, member_id, name, category, transport, url, description, enabled, headers_json,
                                    discovered_tools_json, allowed_tools_json, tool_schemas_json)
           VALUES (?, ?, 'Jira MCP', 'Tickets', 'http', ?, ?, 1, ?, ?, '[]', ?)""",
        (new_id("mcp"), member_id, url, "The project's Jira (mock Jira MCP; same tool names as Atlassian Rovo MCP)",
         json.dumps({"X-Jira-User": row[1] or "jarvis-bot"}), json.dumps([t["name"] for t in TOOLS]), json.dumps(TOOLS)),
    )


def _add_jira_mcps(conn: sqlite3.Connection) -> None:
    for (mid,) in conn.execute(
        "SELECT m.id FROM members m JOIN projects p ON p.id = m.project_id WHERE p.jira_mode = 'mock' "
        "AND EXISTS (SELECT 1 FROM agent_configs a WHERE a.member_id = m.id)"  # MCPs are tools for an agent
    ).fetchall():
        add_jira_mcp(conn, mid)


def _add_jenkins_mcp(conn: sqlite3.Connection) -> None:
    """Demo project: a read-only Jenkins MCP for DEVOPS and REVIEWER, off until someone sets its credentials."""
    for member_id in ("mem_devops", "mem_reviewer"):
        if not conn.execute("SELECT 1 FROM members WHERE id = ?", (member_id,)).fetchone():
            continue
        if conn.execute("SELECT 1 FROM mcp_servers WHERE member_id = ? AND name = 'Jenkins MCP'", (member_id,)).fetchone():
            continue
        conn.execute(
            """INSERT INTO mcp_servers (id, member_id, name, category, transport, url, description, enabled,
                                        headers_json, discovered_tools_json, allowed_tools_json)
               VALUES (?, ?, 'Jenkins MCP', 'CI', 'http', ?, ?, 0, '{}', ?, ?)""",
            (new_id("mcp"), member_id, JENKINS_MCP_URL,
             "Read Jenkins jobs, builds, logs and test results (read-only tools)",
             json.dumps(JENKINS_READ_TOOLS), json.dumps(JENKINS_READ_TOOLS)),
        )


def _add_demo_reviewer(conn: sqlite3.Connection) -> None:
    """The demo project gets a tech lead (maintainer) with a REVIEWER agent, and a TEST server with its own checkout."""
    if not conn.execute("SELECT 1 FROM projects WHERE id = 'proj_pay_core'").fetchone():
        return
    if not conn.execute("SELECT 1 FROM members WHERE id = 'mem_reviewer'").fetchone():
        conn.execute(
            "INSERT INTO members (id, project_id, name, email, role, is_maintainer) "
            "VALUES ('mem_reviewer', 'proj_pay_core', 'Quang Do', 'quang@company.com', 'REVIEWER', 1)"
        )
        conn.execute(
            """INSERT INTO agent_configs (id, project_id, member_id, role, display_name, model, system_prompt,
                                          default_server_id)
               VALUES ('ag_reviewer', 'proj_pay_core', 'mem_reviewer', 'REVIEWER', 'Code Review Agent', ?, ?, NULL)""",
            (settings.llm_default_model, REVIEWER_PROMPT),
        )
    test_ws = str(Path("./data/workspaces/test-server").resolve())
    sample_ws = str(Path("./data/workspaces/srv-nam-dev").resolve())
    conn.execute("UPDATE servers SET work_dir = ? WHERE id = 'srv_env_test' AND work_dir = ?", (test_ws, sample_ws))


def _ensure_sample_workspace() -> str:
    """Create a real local sandbox folder so the user can test real shell & file ops on day 1."""
    ws = Path("./data/workspaces/srv-nam-dev").resolve()
    ws.mkdir(parents=True, exist_ok=True)
    readme = ws / "README.md"
    if not readme.exists():
        readme.write_text(
            "# Pay-Core (Local Dev Server Workspace)\n\n"
            "This directory simulates your personal remote dev server (`srv-nam-dev`).\n"
            "You can switch this server to `ssh` or `docker` mode in the Servers page to target a real Linux/K8s host.\n",
            encoding="utf-8",
        )
    src_dir = ws / "src"
    src_dir.mkdir(exist_ok=True)
    refund_file = src_dir / "refund_service.py"
    if not refund_file.exists():
        refund_file.write_text(
            '"""QR Refund service for PAY-412."""\n\n'
            "MAX_RETRIES = 3\n\n"
            "def process_refund(refund_id: str, idempotency_key: str) -> dict:\n"
            '    return {"refund_id": refund_id, "key": idempotency_key, "status": "ok", "retries": 0}\n',
            encoding="utf-8",
        )
    compose = ws / "docker-compose.yml"
    if not compose.exists():
        compose.write_text(
            "services:\n"
            "  pay-api:\n"
            "    image: python:3.12-slim\n"
            "    ports:\n"
            '      - "8080:8080"\n'
            "  redis:\n"
            "    image: redis:7-alpine\n",
            encoding="utf-8",
        )
    return str(ws)


def init_db() -> None:
    sample_ws = _ensure_sample_workspace()
    with get_conn() as conn:
        conn.executescript(SCHEMA_SQL)
        _migrate(conn)
        count = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        if count > 0:
            return

        ts = now_iso()
        proj_id = "proj_pay_core"
        conn.execute(
            """INSERT INTO projects (id, name, key, description, created_at,
                                     jira_mode, jira_project_key, jira_status_map_json)
               VALUES (?, ?, ?, ?, ?, 'mock', ?, ?)""",
            (
                proj_id,
                "Pay-Core",
                "PAY",
                "Core payment & QR refund microservices platform with 4 K8s/Docker environments and role-based agents.",
                ts,
                "PAY",
                json.dumps(DEFAULT_MOCK_STATUS_MAP),
            ),
        )

        # 6 Role Members
        members = [
            ("mem_po", "Jihoon Kim", "jihoon@company.com", "PO"),
            ("mem_pm", "Trang Nguyen", "trang@company.com", "PM"),
            ("mem_ba", "Linh Tran", "linh@company.com", "BA"),
            ("mem_dev", "Nam Le", "nam@company.com", "DEV"),
            ("mem_tester", "Minh Pham", "minh@company.com", "TESTER"),
            ("mem_devops", "Huy Vo", "huy@company.com", "DEVOPS"),
        ]
        for mid, name, email, role in members:
            conn.execute(
                "INSERT INTO members (id, project_id, name, email, role) VALUES (?, ?, ?, ?, ?)",
                (mid, proj_id, name, email, role),
            )

        # 4 Shared Project Servers + Personal Servers
        servers = [
            (
                "srv_env_dev", proj_id, "DEV Server (Shared)", "project_env", "dev", None,
                "local", "10.24.10.11", 22, "dev-runner", "", "", sample_ws, "Docker Compose + k3s", 0, "online",
            ),
            (
                "srv_env_test", proj_id, "TEST Server (QA Shared)", "project_env", "test", None,
                "local", "10.24.10.12", 22, "qa-runner", "", "", sample_ws, "K8s (ns: pay-test) + Playwright", 0, "online",
            ),
            (
                "srv_env_staging", proj_id, "STAGING Server", "project_env", "staging", None,
                "ssh", "10.24.10.13", 22, "deploy", "~/.ssh/id_ed25519", "", "/srv/staging", "K8s + ArgoCD", 0, "configured",
            ),
            (
                "srv_env_prod", proj_id, "PRODUCTION Server", "project_env", "production", None,
                "ssh", "10.24.10.20", 22, "ops-ro", "~/.ssh/id_ed25519", "", "/srv/prod", "K8s Prod Cluster (Read-Only Guard)", 1, "guarded",
            ),
            (
                "srv_u_nam", proj_id, "srv-nam-dev (Personal)", "personal", "personal", "mem_dev",
                "local", "127.0.0.1", 22, "nam", "", "", sample_ws, "Local / SSH Dev Workspace", 0, "online",
            ),
            (
                "srv_u_minh", proj_id, "srv-minh-qa (Personal)", "personal", "personal", "mem_tester",
                "local", "127.0.0.1", 22, "minh", "", "", sample_ws, "QA Playwright + API Runner", 0, "online",
            ),
            (
                "srv_u_linh", proj_id, "sandbox-linh-ba (Personal)", "personal", "personal", "mem_ba",
                "local", "127.0.0.1", 22, "linh", "", "", sample_ws, "Spec & Prototype Sandbox", 0, "online",
            ),
            (
                "srv_u_huy", proj_id, "srv-huy-ops (Personal)", "personal", "personal", "mem_devops",
                "local", "127.0.0.1", 22, "huy", "", "", sample_ws, "kubectl + Helm + Docker Bastion", 0, "online",
            ),
        ]
        for row in servers:
            conn.execute(
                """INSERT INTO servers (
                    id, project_id, name, scope, env_tier, owner_member_id,
                    exec_mode, host, port, username, ssh_key_path, docker_container,
                    work_dir, runtime_stack, read_only, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                row,
            )

        # Agent Configs per role member
        agent_defs = [
            ("ag_po", "mem_po", "PO", "PO Product Strategy Agent", settings.llm_default_model,
             "You are the Product Owner Agent. Clarify business requirements, define KPIs, and structure Jira epics/stories.", "srv_u_linh"),
            ("ag_pm", "mem_pm", "PM", "PM Delivery & Sprint Agent", settings.llm_default_model,
             "You are the Project Manager Agent. Track sprint milestones, identify blockers across BA/Dev/Tester/DevOps, and keep Jira updated.", "srv_u_linh"),
            ("ag_ba", "mem_ba", "BA", "BA Spec & Design Agent", settings.llm_default_model,
             "You are the Business Analyst Agent. Use the linked Jira project plus Figma MCP and Penpot MCP to produce crisp functional specs and edge-case matrices for Dev.", "srv_u_linh"),
            ("ag_dev", "mem_dev", "DEV", "Dev Coding & Server Agent", settings.llm_default_model,
             "You are the Software Engineer Agent. Implement Jira tickets directly on the developer's remote server, run Docker/pytest checks, and prepare PRs.", "srv_u_nam"),
            ("ag_tester", "mem_tester", "TESTER", "QA Automation & Test Agent", settings.llm_default_model,
             "You are the Tester Agent. Run automated API/E2E checks on the TEST server, verify acceptance criteria from BA, and report clear bug repros in Jira.", "srv_u_minh"),
            ("ag_devops", "mem_devops", "DEVOPS", "DevOps / SRE Release Agent", settings.llm_default_model,
             "You are the DevOps Agent. Inspect Docker Compose & Kubernetes health across DEV/TEST/STAGING/PROD and verify safe rollouts.", "srv_u_huy"),
        ]
        for aid, mid, role, dname, model, prompt, srv_id in agent_defs:
            conn.execute(
                """INSERT INTO agent_configs (
                    id, project_id, member_id, role, display_name, model, system_prompt, default_server_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (aid, proj_id, mid, role, dname, model, prompt, srv_id),
            )

        # Role-tailored MCP Server Presets
        mcp_presets = [
            # BA
            # BA's design tool: the real Penpot MCP is set up by _add_penpot_mcp
            ("mem_ba", "Confluence MCP", "Docs", "http", "", "Publish functional specification pages", 0, ["create_page", "search_docs"]),
            # TESTER: the real Playwright MCP is set up by _add_playwright_mcp
            # DEV / DEVOPS: git runs through bash; branches and MRs through the project's code host (mr_* tools).
            # PO & PM
            ("mem_po", "Confluence MCP", "Docs", "http", "", "Draft PRDs and product roadmaps", 1, ["create_page", "search_docs"]),
            ("mem_pm", "Slack / Teams MCP", "Comms", "http", "", "Post automated sprint and release updates", 1, ["post_summary"]),
        ]
        for mid, name, cat, transport, url, desc, enabled, tools in mcp_presets:
            conn.execute(
                """INSERT INTO mcp_servers (
                    id, member_id, name, category, transport, url, description, enabled, headers_json, discovered_tools_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (new_id("mcp"), mid, name, cat, transport, url, desc, enabled, "{}", json.dumps(tools)),
            )

        # Sample Tickets
        tickets = [
            ("tkt_412", proj_id, "PAY-412", "Add QR Refund Retry & Idempotency Key",
             "Retry QR refund up to 3 times using X-Refund-Key idempotency lock and verify on TEST server.", "dev", "High", "DEV", ts),
            ("tkt_415", proj_id, "PAY-415", "Merchant Settlement Export (CSV/PDF)",
             "Pull Figma & Penpot export modal states and produce API specification for Dev.", "spec", "Medium", "BA", ts),
            ("tkt_409", proj_id, "PAY-409", "Card Tokenization Rotation Webhook QA",
             "Run Playwright + API regression suite on TEST server before staging promotion.", "test", "High", "TESTER", ts),
            ("tkt_405", proj_id, "PAY-405", "Rollout v2.4.0-rc2 to Staging K8s Cluster",
             "Verify STAGING pods and ArgoCD diff before scheduling guarded production release.", "release", "High", "DEVOPS", ts),
            ("tkt_418", proj_id, "PAY-418", "Support Split Payment with Loyalty Points",
             "Define epic scope, user stories, and KPI acceptance criteria.", "backlog", "Medium", "PO", ts),
        ]
        for t in tickets:
            conn.execute(
                """INSERT INTO tickets (
                    id, project_id, jira_key, title, description, stage, priority, active_role, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                t,
            )

        # Initial conversation history on PAY-412
        conn.execute(
            """INSERT INTO thread_messages (
                id, project_id, thread_key, sender_type, sender_name, role, content, tool_calls_json, target_server_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                new_id("msg"),
                proj_id,
                "PAY-412",
                "agent",
                "BA Spec & Design Agent (Linh)",
                "BA",
                "Synced Jira PAY-412 and reviewed the Figma/Penpot refund modal specs. Acceptance criteria: retry up to 3 times with idempotency key `X-Refund-Key`, prevent duplicate payouts, and verify unit + E2E tests. Ready for **@dev** on `srv-nam-dev`.",
                json.dumps([
                    {
                        "tool": "jira_get_issue",
                        "summary": "Loaded PAY-412 acceptance criteria",
                        "output": "PAY-412 [High] — Sprint 24 · QR Refund Retry & Idempotency",
                        "ok": True,
                    },
                    {
                        "tool": "mcp:Figma MCP/get_frame_nodes",
                        "summary": "Extracted RefundFlow/RetryState UI states",
                        "output": "States: idle, retrying(1..3), success, timeout_fallback",
                        "ok": True,
                    },
                ]),
                "srv_u_nam",
                ts,
            ),
        )
        conn.execute(
            "INSERT INTO threads (project_id, thread_key, active_role, updated_at) VALUES (?, 'PAY-412', 'BA', ?)",
            (proj_id, ts),
        )
        _add_demo_reviewer(conn)
        _add_jenkins_mcp(conn)
        _add_jira_mcps(conn)
        _add_playwright_mcp(conn)
        _add_penpot_mcp(conn)
        _add_spec_tools(conn)
        _add_tech_lead(conn)
        _add_deploy_pipeline(conn)
        _move_envs_to_table(conn)
