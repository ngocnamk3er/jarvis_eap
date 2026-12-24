"""A project's code host: its repository link, merge requests, and the human merge."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from app.api.workspace import _load_project, _project, _sender, _servers, on_merged
from app.db import get_conn
from app.models import CodeConfigOut, CodeConfigUpdate, MergeDecision, MergeRequestOut
from app.services import spec_review
from app.services.code_host import BRANCH_RE, CodeHostError, MergeRequest, code_host_for, setup_workspaces

router = APIRouter(prefix="/api/projects/{project_id}/code", tags=["code"])


def _host(project: dict[str, Any]):
    try:
        return code_host_for(project)
    except CodeHostError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _out(project: dict[str, Any], host: Any, mr: MergeRequest) -> dict[str, Any]:
    return {**mr.to_dict(), **await spec_review.status(project["id"], host, mr)}


def _config_out(p: dict[str, Any]) -> dict[str, Any]:
    try:
        host = code_host_for(p)
        remote, web = host.remote_url, host.web_url
    except CodeHostError:
        remote, web = "", ""
    return {
        "git_mode": p["git_mode"],
        "git_base_url": p["git_base_url"],
        "git_project_path": p["git_project_path"],
        "git_default_branch": p["git_default_branch"],
        "ci_command": p["ci_command"],
        "has_token": bool(p["git_token"]),
        "remote_url": remote,
        "web_url": web,
    }


@router.get("", response_model=CodeConfigOut)
def get_code_config(project_id: str):
    return _config_out(_load_project(project_id))


@router.put("", response_model=CodeConfigOut)
def update_code_config(project_id: str, body: CodeConfigUpdate):
    with get_conn() as conn:
        current = _project(conn, project_id)
        if current.get("template") and any(
                v is not None and str(v).strip().strip("/").rstrip("/") != str(current[k])
                for k, v in (("git_mode", body.git_mode), ("git_base_url", body.git_base_url),
                             ("git_project_path", body.git_project_path))):
            raise HTTPException(status_code=409, detail="The tools were fixed when this project was created from its template: version control cannot be changed")
        updates: dict[str, Any] = {}
        if body.git_mode is not None:
            updates["git_mode"] = body.git_mode
        if body.git_base_url is not None:
            updates["git_base_url"] = body.git_base_url.strip().rstrip("/")
        if body.git_project_path is not None:
            updates["git_project_path"] = body.git_project_path.strip().strip("/")
        if body.ci_command is not None:
            updates["ci_command"] = body.ci_command.strip()
        if body.git_default_branch is not None:
            if not BRANCH_RE.match(body.git_default_branch.strip()):
                raise HTTPException(status_code=400, detail="Invalid branch name")
            updates["git_default_branch"] = body.git_default_branch.strip()
        if body.git_token:  # empty keeps the stored token
            updates["git_token"] = body.git_token.strip()
        if updates:
            conn.execute(f"UPDATE projects SET {', '.join(f'{k} = ?' for k in updates)} WHERE id = ?",
                         [*updates.values(), project_id])
        return _config_out(_project(conn, project_id))


@router.post("/test")
async def test_code(project_id: str):
    try:
        host = code_host_for(_load_project(project_id))
        who = await host.whoami()
        sha = await host.branch_sha(host.default_branch)
    except CodeHostError as exc:
        return {"ok": False, "detail": str(exc)}
    head = f"{host.default_branch} at {sha[:10]}" if sha else f"no {host.default_branch} branch yet (run Set up)"
    return {"ok": True, "detail": f"Connected: {who}. {head}."}


@router.post("/setup")
async def setup_code(project_id: str):
    """Point every local server workspace at the repository, importing the DEV workspace if the repo is empty."""
    with get_conn() as conn:
        project = _project(conn, project_id)
        servers = _servers(conn, project_id)
        dev = conn.execute("SELECT default_server_id FROM agent_configs WHERE project_id = ? AND role = 'DEV' LIMIT 1",
                           (project_id,)).fetchone()
    seed = next((s["work_dir"] for s in servers if dev and s["id"] == dev[0]), None)
    try:
        report = await setup_workspaces(project, servers, seed)
    except CodeHostError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"ok": True, "report": report}


@router.get("/mrs", response_model=list[MergeRequestOut])
async def list_mrs(project_id: str, state: str = "all"):
    project = _load_project(project_id)
    host = _host(project)
    try:
        for mr in await host.sync():  # gitlab: notice MRs a maintainer merged in GitLab since the last look
            await on_merged(project, mr, mr.merged_by or "a maintainer")
        return [await _out(project, host, m) for m in await host.list_mrs(state)]
    except CodeHostError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/mrs/{iid}", response_model=MergeRequestOut)
async def get_mr(project_id: str, iid: int):
    project = _load_project(project_id)
    host = _host(project)
    try:
        return await _out(project, host, await host.get_mr(iid))
    except CodeHostError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/mrs/{iid}/spec-approve", response_model=MergeRequestOut)
async def approve_spec(project_id: str, iid: int, body: MergeDecision):
    """The Tech Lead approves the docs/spec changes of an MR at its current head (a person, never an agent)."""
    with get_conn() as conn:
        project = _project(conn, project_id)
        sender = _sender(conn, project_id, body.sender_member_id)
    if sender["role"] != spec_review.TECH_LEAD:
        raise HTTPException(status_code=403, detail=f"{sender['name']} is not a Tech Lead of this project")
    host = _host(project)
    try:
        mr = await host.get_mr(iid)
        st = await spec_review.status(project_id, host, mr)
    except CodeHostError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if mr.state != "opened":
        raise HTTPException(status_code=409, detail=f"MR !{iid} is {mr.state}")
    if not st["spec_files"]:
        raise HTTPException(status_code=409, detail=f"MR !{iid} does not change docs/spec: nothing to approve")
    if not mr.sha:
        raise HTTPException(status_code=409, detail=f"MR !{iid} has no head commit yet")
    spec_review.approve(project_id, mr, sender)
    try:
        await host.comment(iid, sender["name"], f"**Spec approved** (Tech Lead) at {mr.sha[:10]}: "
                                                + ", ".join(st["spec_files"]))
    except CodeHostError:
        pass  # the approval is recorded either way
    return await _out(project, host, await host.get_mr(iid))


@router.get("/mrs/{iid}/diff")
async def get_mr_diff(project_id: str, iid: int):
    try:
        return {"diff": await _host(_load_project(project_id)).diff(iid)}
    except CodeHostError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/mrs/{iid}/merge", response_model=MergeRequestOut)
async def merge_mr(project_id: str, iid: int, body: MergeDecision):
    """Only a human maintainer merges. In gitlab mode that happens in GitLab; this endpoint refuses and says where."""
    with get_conn() as conn:
        project = _project(conn, project_id)
        sender = _sender(conn, project_id, body.sender_member_id)
    if not sender.get("is_maintainer"):
        raise HTTPException(status_code=403, detail=f"{sender['name']} is not a maintainer of this project")
    host = _host(project)
    try:
        current = await host.get_mr(iid)
        if block := spec_review.merge_block(current, await spec_review.status(project_id, host, current)):
            raise HTTPException(status_code=409, detail=block)
        mr = await host.merge(iid, sender["name"])
    except CodeHostError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await on_merged(project, mr, sender["name"])
    return mr.to_dict()
