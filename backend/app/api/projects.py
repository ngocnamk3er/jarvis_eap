from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException

from app.config import settings
from app.db import add_jira_mcp, get_conn, new_id
from app.models import MemberCreate, MemberOut, ProjectFromTemplate, ProjectOut, ToolCredentials
from app.project_templates import TEMPLATES, public
from app.services import environments, project_setup, setup_run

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


@router.post("/pipeline-preview")
def pipeline_preview(body: dict[str, Any]):
    """The Jenkinsfiles, GitOps base and Jenkins jobs an unfinished creation form would make."""
    return project_setup.preview_pipeline(body)


@router.post("/check-tools")
async def check_tools(body: dict[str, Any]):
    """Try the GitLab and Jenkins credentials of a creation form before anything is made."""
    return {"checks": await project_setup.check_tools(body)}


@router.post("/from-template", response_model=ProjectOut)
async def create_from_template(body: ProjectFromTemplate):
    data = body.model_dump()
    try:
        repos = await project_setup.make_repositories(data)
        pid = project_setup.create(data, git_token=repos[0] if repos else None)
    except project_setup.SetupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    envs = environments.list_envs(pid)
    setup_run.start(pid, f"base/ and overlays {', '.join(e['name'] for e in envs)} committed" if envs else "",
                    repos_detail=repos[1] if repos else "")
    with get_conn() as conn:
        return _out(conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone())


@router.post("/{project_id}/pipeline")
async def adopt_pipeline(project_id: str, body: dict[str, Any]):
    """Give an existing GitLab + Jenkins project the generated pipeline: replaces its Jenkins jobs with ones that read
    the Jenkinsfiles from the repository and opens the merge request that adds them (body: {values, files})."""
    try:
        project_setup.adopt_pipeline(project_id, body)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except project_setup.SetupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return setup_run.start_pipeline(project_id)


@router.get("/{project_id}/setup")
def setup_status(project_id: str):
    """How the setting up of a new project goes, step by step (state none: nothing started by this process)."""
    return setup_run.status(project_id)


@router.post("/{project_id}/setup/{step}/retry")
async def setup_retry(project_id: str, step: str):
    try:
        return setup_run.retry(project_id, step)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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
        # The new member's sandbox and role agent (the sandbox starts with Servers → Start, or Code → Set up)
        slug = body.name.lower().split()[0]
        srv_id = project_setup.workspace_server(conn, project_id, f"ws-{slug}-{body.role.lower()}", mid)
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
