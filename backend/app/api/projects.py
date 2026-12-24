from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException

from app.config import settings
from app.db import DEFAULT_MOCK_STATUS_MAP, add_jira_mcp, get_conn, new_id, now_iso
from app.models import MemberCreate, MemberOut, ProjectCreate, ProjectFromTemplate, ProjectOut, ToolCredentials
from app.project_templates import TEMPLATES, public
from app.services import project_setup

router = APIRouter(prefix="/api/projects", tags=["projects"])


def _out(row) -> dict:
    d = dict(row)
    d["scope"] = json.loads(d.get("scope_json") or "[]")
    return d


@router.get("", response_model=list[ProjectOut])
def list_projects():
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM projects ORDER BY created_at ASC").fetchall()
        return [_out(r) for r in rows]


@router.get("/templates")
def list_templates():
    return [public(t) for t in TEMPLATES.values()]


@router.post("/from-template", response_model=ProjectOut)
async def create_from_template(body: ProjectFromTemplate):
    try:
        pid = project_setup.create(body.model_dump())
    except project_setup.SetupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await project_setup.discover_all(pid)
    with get_conn() as conn:
        return _out(conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone())


@router.get("/{project_id}/tools")
def list_tools(project_id: str):
    return project_setup.list_tools(project_id)


@router.put("/{project_id}/tools/{tool_id}/credentials")
def set_tool_credentials(project_id: str, tool_id: str, body: ToolCredentials):
    try:
        return project_setup.set_credentials(project_id, tool_id, body.values)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except project_setup.SetupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{project_id}/tools/{tool_id}/discover")
async def discover_tool(project_id: str, tool_id: str):
    try:
        return await project_setup.discover(project_id, tool_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("", response_model=ProjectOut)
def create_project(body: ProjectCreate):
    pid = new_id("proj")
    ts = now_iso()
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO projects (id, name, key, description, created_at,
                                     jira_mode, jira_project_key, jira_status_map_json)
               VALUES (?, ?, ?, ?, ?, 'mock', ?, ?)""",
            (pid, body.name, body.key.upper(), body.description, ts, body.key.upper(), json.dumps(DEFAULT_MOCK_STATUS_MAP)),
        )
        # Automatically provision the 4 core environment records for every new project
        env_defaults = [
            ("DEV Server", "dev", "10.24.10.11", 0, "online"),
            ("TEST Server (QA)", "test", "10.24.10.12", 0, "online"),
            ("STAGING Server", "staging", "10.24.10.13", 0, "configured"),
            ("PRODUCTION Server", "production", "10.24.10.20", 1, "guarded"),
        ]
        for sname, tier, host, ro, status in env_defaults:
            conn.execute(
                """INSERT INTO servers (
                    id, project_id, name, scope, env_tier, owner_member_id,
                    exec_mode, host, port, username, ssh_key_path, docker_container,
                    work_dir, runtime_stack, read_only, status
                ) VALUES (?, ?, ?, 'project_env', ?, NULL, 'ssh', ?, 22, 'ubuntu', '', '', '/srv/app', 'Docker Compose / K8s', ?, ?)""",
                (new_id("srv"), pid, f"{body.key.upper()} {sname}", tier, host, ro, status),
            )
        conn.execute(
            "INSERT INTO threads (project_id, thread_key, active_role, updated_at) VALUES (?, '_project', 'PO', ?)",
            (pid, ts),
        )
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
        return _out(row)


@router.get("/{project_id}/members", response_model=list[MemberOut])
def list_members(project_id: str):
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM members WHERE project_id = ? ORDER BY id ASC", (project_id,)).fetchall()
        return [dict(r) for r in rows]


@router.post("/{project_id}/members", response_model=MemberOut)
def add_member(project_id: str, body: MemberCreate):
    mid = new_id("mem")
    with get_conn() as conn:
        proj = conn.execute("SELECT id FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not proj:
            raise HTTPException(status_code=404, detail="Project not found")
        conn.execute(
            "INSERT INTO members (id, project_id, name, email, role) VALUES (?, ?, ?, ?, ?)",
            (mid, project_id, body.name, body.email, body.role),
        )
        # Auto-create personal server record + role agent config for new employee
        srv_id = new_id("srv")
        slug = body.name.lower().split()[0]
        conn.execute(
            """INSERT INTO servers (
                id, project_id, name, scope, env_tier, owner_member_id,
                exec_mode, host, port, username, ssh_key_path, docker_container,
                work_dir, runtime_stack, read_only, status
            ) VALUES (?, ?, ?, 'personal', 'personal', ?, 'local', '127.0.0.1', 22, ?, '', '', './data/workspaces', 'Personal Sandbox / SSH', 0, 'online')""",
            (srv_id, project_id, f"srv-{slug}-{body.role.lower()}", mid, slug),
        )
        conn.execute(
            """INSERT INTO agent_configs (
                id, project_id, member_id, role, display_name, model, system_prompt, default_server_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                new_id("ag"),
                project_id,
                mid,
                body.role,
                f"{body.name}'s {body.role} Agent",
                settings.llm_default_model,
                f"You are {body.name}'s {body.role} Agent. Help solve project tickets using configured MCP tools and attached servers.",
                srv_id,
            ),
        )
        add_jira_mcp(conn, mid)
        row = conn.execute("SELECT * FROM members WHERE id = ?", (mid,)).fetchone()
        return dict(row)
