"""Deployments: Jenkins (or the platform's own CI, services/builder.py) builds and releases, ArgoCD (or with Docker
the platform, services/docker_cd.py) deploys (GitOps). The platform starts CI after a merge, reads
status, and starts a release when the DEVOPS agent asks for one and the environment's rules allow it.

A project's deploy config (projects.deploy_json):
  {"jenkins_url": ..., "ci_job": ..., "promote_job": ..., "argocd_url": ..., "gitops_repo": ...,
   "namespace_prefix": ..., "env_url_template": ..., "node_ports": [lo, hi], "cd": "argocd" | "docker"}
  (with Docker: no argocd_url and namespace_prefix; bind_address instead; "cd" is missing on projects made before)
  (with the platform's own CI: "ci": "builtin" and no jenkins_url, ci_job, promote_job)
Its environments are rows of the environments table (services/environments.py); deploy_config adds them as "envs".
Jenkins credentials are not stored here: the platform uses the project's Jenkins MCP credentials.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from app.db import get_conn
from app.services import builder, docker_cd, environments
from app.services.pipeline import rollout_by


def deploy_config(project: dict[str, Any]) -> dict[str, Any] | None:
    try:
        cfg = json.loads(project.get("deploy_json") or "")
    except (TypeError, json.JSONDecodeError):
        return None
    if not (isinstance(cfg, dict) and (cfg.get("jenkins_url") or builder.is_builtin(cfg))):
        return None
    return {**cfg, "project_id": project["id"], "envs": environments.list_envs(project["id"])}


def env_url(cfg: dict[str, Any] | None, name: str) -> str:
    return next((e["url"] for e in (cfg or {}).get("envs", []) if e.get("name") == name), "")


def auto_envs(cfg: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Environments CI deploys after every merge."""
    return [e for e in (cfg or {}).get("envs", []) if e.get("auto_deploy")]


def qa_env(cfg: dict[str, Any] | None) -> dict[str, Any] | None:
    """Where TESTER verifies merged work: the environment marked for QA, else the first one CI deploys."""
    envs = (cfg or {}).get("envs", [])
    return next((e for e in envs if e.get("qa")), None) or next(iter(auto_envs(cfg)), None)


def describe_pipeline(cfg: dict[str, Any]) -> str:
    """One line per environment, for the agents' instructions."""
    lines = []
    for e in cfg.get("envs", []):
        how = "deployed by CI after every merge" if e["auto_deploy"] else f"released from {e['promote_from']}"
        extra = []
        if e["protected"]:
            extra.append(f"protected: {' or '.join(e['approver_roles'])} approves each release in Deployments")
        if e["qa"]:
            extra.append("QA happens here")
        lines.append(f"- {e['name']} {e['url']}: {how}" + (f" ({'; '.join(extra)})" if extra else ""))
    return "\n".join(lines)


def jenkins_auth(project_id: str) -> str:
    """The Authorization header of a Jenkins MCP configured in this project (the platform's own Jenkins access):
    the one the project was created with, else one a member added in Agent Studio (projects made before templates)."""
    with get_conn() as conn:
        tool = conn.execute("SELECT headers_json FROM project_tools WHERE project_id = ? AND provider = 'jenkins'",
                            (project_id,)).fetchone()
        if tool and json.loads(tool[0] or "{}").get("Authorization"):
            return json.loads(tool[0])["Authorization"]
        rows = conn.execute(
            "SELECT s.headers_json FROM mcp_servers s JOIN members m ON m.id = s.member_id "
            "WHERE m.project_id = ? AND s.url LIKE '%/mcp-server/%'", (project_id,)).fetchall()
    for (headers,) in rows:
        auth = json.loads(headers or "{}").get("Authorization")
        if auth:
            return auth
    return ""


async def trigger_ci(project: dict[str, Any], sha: str) -> tuple[bool, str]:
    """Start the CI job (test, build, push, deploy to dev) for one commit."""
    cfg = deploy_config(project)
    if not cfg:
        return False, "no deploy pipeline configured"
    if builder.is_builtin(cfg):
        b = builder.start_ci(project, cfg, sha)
        return True, f"platform build #{b['number']}"
    auth = jenkins_auth(project["id"])
    if not auth:
        return False, "no Jenkins credentials (set them on a Jenkins MCP in Agent Studio)"
    url = f"{cfg['jenkins_url'].rstrip('/')}/job/{cfg['ci_job']}/buildWithParameters"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(url, params={"GIT_SHA": sha,
                                                  "DEPLOY_ENVS": ",".join(e["name"] for e in auto_envs(cfg))},
                                     headers={"Authorization": auth})
    except httpx.HTTPError as exc:
        return False, f"Jenkins unreachable: {exc}"
    if resp.status_code not in (200, 201):
        return False, f"Jenkins answered HTTP {resp.status_code}"
    return True, f"{cfg['jenkins_url'].rstrip('/')}/job/{cfg['ci_job']}/"


def health_path(cfg: dict[str, Any]) -> str:
    """The app's health check path: the one on the creation form (the GitOps readiness probe uses it too)."""
    return ((cfg.get("pipeline") or {}).get("ctx") or {}).get("health_path") or "/health"


async def _health(client: httpx.AsyncClient, env: dict[str, Any], path: str = "/health") -> dict[str, Any]:
    out = {"name": env["name"], "url": env["url"], "ok": False, "version": "", "detail": ""}
    try:
        resp = await client.get(env["url"].rstrip("/") + path)
        data = resp.json()
        # up: answers 200 with JSON; a "status" field, when the app gives one, must say ok
        ok = resp.status_code == 200 and isinstance(data, dict) and str(data.get("status", "ok")).lower() == "ok"
        out.update(ok=ok, version=str(data.get("version", "")) if isinstance(data, dict) else "")
    except (httpx.HTTPError, ValueError) as exc:
        out["detail"] = str(exc)[:200] or exc.__class__.__name__
    return out


async def _builds(client: httpx.AsyncClient, cfg: dict[str, Any], job: str, auth: str) -> list[dict[str, Any]]:
    url = (f"{cfg['jenkins_url'].rstrip('/')}/job/{job}/api/json"
           "?tree=builds[number,displayName,result,building,timestamp,duration,url]{0,6}")
    try:
        resp = await client.get(url, headers={"Authorization": auth})
        builds = resp.json().get("builds", []) if resp.status_code == 200 else []
    except (httpx.HTTPError, ValueError):
        return []
    return [{"job": job, "number": b.get("number"), "name": b.get("displayName", ""),
             "result": "RUNNING" if b.get("building") else (b.get("result") or ""),
             "timestamp": b.get("timestamp"), "duration_ms": b.get("duration"), "url": b.get("url", "")}
            for b in builds]


async def status(project: dict[str, Any]) -> dict[str, Any]:
    """What runs where (each env's /health), what Git asks for, what waits to be released, and the latest builds."""
    cfg = deploy_config(project)
    if not cfg:
        return {"configured": False}
    own = builder.is_builtin(cfg)
    auth = "" if own else jenkins_auth(project["id"])

    async def nothing() -> list[dict[str, Any]]:
        return []

    async with httpx.AsyncClient(timeout=4) as client:
        health, ci, rel = await asyncio.gather(
            asyncio.gather(*(_health(client, e, health_path(cfg)) for e in cfg["envs"])),
            nothing() if own else _builds(client, cfg, cfg["ci_job"], auth),
            nothing() if own or not cfg.get("promote_job") else _builds(client, cfg, cfg["promote_job"], auth),
        )
    if own:
        ci = [_own_build(b) for b in builder.list_builds(project["id"])]
    tags = await asyncio.to_thread(lambda: {e["name"]: environments.read_tag(cfg, e["name"]) for e in cfg["envs"]})
    envs = []
    for e, h in zip(cfg["envs"], health):
        source = tags.get(e["promote_from"], "") if e["promote_from"] else ""
        envs.append({**e, **h, "target_version": tags.get(e["name"], ""),
                     "runtime": docker_cd.env_state(project["id"], e["name"]) if docker_cd.is_docker(cfg) else None,
                     "ready_version": source if source and source != tags.get(e["name"]) else "",
                     "approval": environments.active_approval(project["id"], e["name"]) if e["protected"] else None})
    return {"configured": True, "jenkins_url": cfg.get("jenkins_url", ""), "argocd_url": cfg.get("argocd_url", ""),
            "cd": cfg.get("cd") or ("argocd" if cfg.get("argocd_url") else ""), "ci": "builtin" if own else "jenkins",
            "ci_job": cfg.get("ci_job", ""), "promote_job": cfg.get("promote_job", ""), "envs": envs,
            "manager_roles": sorted(environments.MANAGER_ROLES),
            "builds": sorted([*ci, *rel], key=lambda b: b.get("timestamp") or 0, reverse=True)[:8]}


_STATE = {"success": "SUCCESS", "failed": "FAILURE", "running": "RUNNING", "queued": "RUNNING"}


def _own_build(b: dict[str, Any]) -> dict[str, Any]:
    """A platform build in the shape of a Jenkins one (the Deployments page lists both alike)."""
    from datetime import datetime

    def ms(t: str) -> int | None:
        return int(datetime.fromisoformat(t).timestamp() * 1000) if t else None

    start, end = ms(b["started_at"] or b["created_at"]), ms(b["finished_at"])
    return {"job": b["kind"], "number": b["number"], "name": f"#{b['number']} {b['title']}",
            "result": _STATE.get(b["state"], b["state"].upper()), "timestamp": start,
            "duration_ms": (end - start) if start and end else None, "url": "", "detail": b["detail"]}


def releasable(cfg: dict[str, Any] | None) -> list[str]:
    return [e["name"] for e in (cfg or {}).get("envs", []) if e.get("promote_from")]


async def release(cfg: dict[str, Any] | None, env_name: str, role: str, already: int) -> tuple[bool, str, str]:
    """Release one environment from the one it is released from: the version Git gives that source, through the
    project's Jenkins release job. Only DEVOPS, once per turn, and a protected environment only with an approval
    a person gave for exactly that version."""
    if role != "DEVOPS":
        return False, "Release refused", "Only the DEVOPS agent releases."
    if not cfg:
        return False, "Release refused", "This project has no deploy pipeline."
    if already:
        return False, "Release refused", "One release per turn: report this one, then a human asks for the next."
    env = next((e for e in cfg["envs"] if e["name"] == env_name), None)
    if not env:
        return False, "Release refused", f"No environment '{env_name}'. Releasable: {', '.join(releasable(cfg)) or 'none'}."
    if not env["promote_from"]:
        return False, "Release refused", f"{env_name} is deployed by CI after every merge; nothing to release."
    tag = await asyncio.to_thread(environments.read_tag, cfg, env["promote_from"])
    current = await asyncio.to_thread(environments.read_tag, cfg, env_name)
    if not tag:
        return False, "Release refused", f"{env['promote_from']} has no version yet."
    if tag == current:
        return False, f"{env_name} already runs {tag}", f"{env_name} already runs {tag}, the version of {env['promote_from']}."
    approval = None
    if env["protected"]:
        approval = environments.active_approval(cfg["project_id"], env_name)
        who = " or ".join(env["approver_roles"])
        if not approval:
            return False, f"Release to {env_name} needs approval", (
                f"{env_name} is protected. A {who} must approve releasing {tag} to {env_name} in Deployments "
                f"(button on the {env_name} card). Tell the human that and stop; do not retry.")
        if approval["version"] != tag:
            return False, f"Release to {env_name} needs a new approval", (
                f"{approval['member_name']} approved {approval['version']}, but {env['promote_from']} now has {tag}. "
                f"A {who} must approve {tag}. Tell the human and stop.")
    by = f" (approved by {approval['member_name']})" if approval else ""
    if builder.is_builtin(cfg):
        b = await builder.release(cfg["project_id"], cfg, env["promote_from"], env_name, tag, by)
        if b["state"] != "success":
            return False, "Release failed", f"Platform build #{b['number']} failed: {b['detail']}"
        if approval:
            environments.use_approval(approval["id"])
        return True, f"Release {tag}: {env['promote_from']} → {env_name}{by}", (
            f"Platform build #{b['number']}: {b['detail']}. {rollout_by(cfg)} rolls it out within a minute. Wait "
            f"until {env['url']}{health_path(cfg)} shows version {tag}, smoke-test it, report and stop.")
    auth = jenkins_auth(cfg["project_id"])
    if not auth:
        return False, "Release failed", "No Jenkins credentials (set them on a Jenkins MCP in Agent Studio)."
    url = f"{cfg['jenkins_url'].rstrip('/')}/job/{cfg['promote_job']}/buildWithParameters"
    params = {"FROM": env["promote_from"], "TO": env_name, "TAG": tag}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(url, params=params, headers={"Authorization": auth})
    except httpx.HTTPError as exc:
        return False, "Release failed", f"Jenkins unreachable: {exc}"
    if resp.status_code not in (200, 201):
        return False, "Release failed", f"Jenkins answered HTTP {resp.status_code}"
    if approval:
        environments.use_approval(approval["id"])
    return True, f"Release {tag}: {env['promote_from']} → {env_name}{by}", (
        f"Jenkins job {cfg['promote_job']} started: {tag} from {env['promote_from']} to {env_name}{by}. It changes "
        f"overlays/{env_name} in Git and {rollout_by(cfg)} rolls it out. Check the build with jenkins__getBuild "
        f"(job {cfg['promote_job']}), then wait until {env['url']}{health_path(cfg)} shows version {tag}, smoke-test it, report "
        "and stop.")
