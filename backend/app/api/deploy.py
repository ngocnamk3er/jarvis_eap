"""Deployments view: what each environment runs and the latest Jenkins builds; environments that people add, change
and remove; approvals of releases to protected environments."""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.api.workspace import _load_project
from app.db import get_conn
from app.services import deploy, environments
from app.services.environments import EnvError

router = APIRouter(prefix="/api/projects/{project_id}/deploy", tags=["deploy"])


class EnvBody(BaseModel):
    member_id: str
    name: str | None = None
    promote_from: str | None = None
    auto_deploy: bool | None = None
    qa: bool | None = None
    protected: bool | None = None
    approver_roles: list[str] | None = None
    replicas: int | None = Field(default=None, ge=1, le=5)


class MemberBody(BaseModel):
    member_id: str


def _member(project_id: str, member_id: str) -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM members WHERE id = ? AND project_id = ?", (member_id, project_id)).fetchone()
    if not row:
        raise HTTPException(403, "Not a member of this project.")
    return dict(row)


def _cfg(project: dict[str, Any]) -> dict[str, Any]:
    cfg = deploy.deploy_config(project)
    if not cfg:
        raise HTTPException(400, "This project has no deploy pipeline.")
    return cfg


def _manager(project_id: str, member_id: str) -> dict[str, Any]:
    m = _member(project_id, member_id)
    if not environments.may_manage(m):
        raise HTTPException(403, f"Only {' or '.join(sorted(environments.MANAGER_ROLES))} (or a maintainer) "
                                 "may change environments.")
    return m


async def _run(fn, *args):  # noqa: ANN001 - git work runs off the event loop
    try:
        return await asyncio.to_thread(fn, *args)
    except EnvError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("")
async def deploy_status(project_id: str) -> dict[str, Any]:
    return await deploy.status(_load_project(project_id))


@router.get("/builds/{number}")
async def build_detail(project_id: str, number: int) -> dict[str, Any]:
    """One build of the platform's own CI, with its log."""
    from app.services import builder

    _load_project(project_id)
    b = builder.get_build(project_id, number)
    if not b:
        raise HTTPException(404, f"No build #{number}")
    return b


@router.post("/environments")
async def add_environment(project_id: str, body: EnvBody) -> dict[str, Any]:
    project = _load_project(project_id)
    by = _manager(project_id, body.member_id)
    if not body.name:
        raise HTTPException(400, "Give the environment a name.")
    return await _run(environments.add_env, project, _cfg(project), body.model_dump(exclude={"member_id"}), by)


@router.patch("/environments/{name}")
async def update_environment(project_id: str, name: str, body: EnvBody) -> dict[str, Any]:
    project = _load_project(project_id)
    by = _manager(project_id, body.member_id)
    env = environments.get_env(project_id, name)
    if env and env["protected"] and by["role"] not in env["approver_roles"]:
        raise HTTPException(403, f"{name} is protected: only {' or '.join(env['approver_roles'])} may change it.")
    return await _run(environments.update_env, project, _cfg(project), name,
                      body.model_dump(exclude={"member_id"}, exclude_none=True), by)


@router.delete("/environments/{name}")
async def remove_environment(project_id: str, name: str, member_id: str) -> dict[str, Any]:
    project = _load_project(project_id)
    by = _manager(project_id, member_id)
    return await _run(environments.remove_env, project, _cfg(project), name, by)


@router.post("/environments/{name}/approve")
async def approve_release(project_id: str, name: str, body: MemberBody) -> dict[str, Any]:
    project = _load_project(project_id)
    by = _member(project_id, body.member_id)
    return await _run(environments.approve, project, _cfg(project), name, by)


@router.delete("/environments/{name}/approve")
async def revoke_approval(project_id: str, name: str, member_id: str) -> dict[str, Any]:
    by = _member(project_id, member_id)
    env = environments.get_env(project_id, name)
    if not env or by["role"] not in env["approver_roles"]:
        raise HTTPException(403, "Only an approver of this environment may withdraw its approval.")
    environments.revoke(project_id, name)
    return {"revoked": name}
