"""Deployments: Jenkins builds and releases, ArgoCD deploys (GitOps). The platform only starts CI after a merge
and reads status; promotions are Jenkins jobs the DEVOPS agent may start once a human has approved.

A project's deploy config (projects.deploy_json):
  {"jenkins_url": ..., "ci_job": ..., "promote_job": ..., "argocd_url": ..., "gitops_repo": ...,
   "envs": [{"name": "dev", "url": ...}, {"name": "staging", ...}, {"name": "production", ...}]}
Jenkins credentials are not stored here: the platform uses the project's Jenkins MCP credentials.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import httpx

from app.db import get_conn

PROMOTE_TARGETS = ("staging", "production")


def deploy_config(project: dict[str, Any]) -> dict[str, Any] | None:
    try:
        cfg = json.loads(project.get("deploy_json") or "")
    except (TypeError, json.JSONDecodeError):
        return None
    return cfg if isinstance(cfg, dict) and cfg.get("jenkins_url") else None


def env_url(cfg: dict[str, Any] | None, name: str) -> str:
    return next((e["url"] for e in (cfg or {}).get("envs", []) if e.get("name") == name), "")


def jenkins_auth(project_id: str) -> str:
    """The Authorization header of a Jenkins MCP configured in this project (the platform's own Jenkins access)."""
    with get_conn() as conn:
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
    auth = jenkins_auth(project["id"])
    if not auth:
        return False, "no Jenkins credentials (set them on a Jenkins MCP in Agent Studio)"
    url = f"{cfg['jenkins_url'].rstrip('/')}/job/{cfg['ci_job']}/buildWithParameters"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(url, params={"GIT_SHA": sha}, headers={"Authorization": auth})
    except httpx.HTTPError as exc:
        return False, f"Jenkins unreachable: {exc}"
    if resp.status_code not in (200, 201):
        return False, f"Jenkins answered HTTP {resp.status_code}"
    return True, f"{cfg['jenkins_url'].rstrip('/')}/job/{cfg['ci_job']}/"


async def _health(client: httpx.AsyncClient, env: dict[str, Any]) -> dict[str, Any]:
    out = {"name": env["name"], "url": env["url"], "ok": False, "version": "", "detail": ""}
    try:
        resp = await client.get(env["url"].rstrip("/") + "/health")
        data = resp.json()
        out.update(ok=resp.status_code == 200 and data.get("status") == "ok", version=str(data.get("version", "")))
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
    """What runs where (each env's /health) and the latest CI and release builds."""
    cfg = deploy_config(project)
    if not cfg:
        return {"configured": False}
    auth = jenkins_auth(project["id"])
    async with httpx.AsyncClient(timeout=4) as client:
        envs, ci, rel = await asyncio.gather(
            asyncio.gather(*(_health(client, e) for e in cfg.get("envs", []))),
            _builds(client, cfg, cfg["ci_job"], auth),
            _builds(client, cfg, cfg["promote_job"], auth),
        )
    return {"configured": True, "jenkins_url": cfg["jenkins_url"], "argocd_url": cfg.get("argocd_url", ""),
            "ci_job": cfg["ci_job"], "promote_job": cfg["promote_job"], "envs": list(envs),
            "builds": sorted([*ci, *rel], key=lambda b: b.get("timestamp") or 0, reverse=True)[:8]}


def check_promotion(cfg: dict[str, Any] | None, role: str, args: dict[str, Any], human_request: str,
                    already: int) -> str:
    """Why a Jenkins triggerBuild call must be refused, or "" when it may go ahead.

    Only the DEVOPS agent, only the project's promote job, one release per turn, and production only when the
    human who started this turn asked for production in their own words."""
    if role != "DEVOPS":
        return "Only the DEVOPS agent may start Jenkins jobs."
    if not cfg:
        return "This project has no deploy pipeline."
    job = str(args.get("jobFullName", "")).strip("/")
    if job != cfg["promote_job"]:
        return f"Only the release job {cfg['promote_job']} may be started (CI runs by itself after a merge)."
    target = str((args.get("parameters") or {}).get("TARGET", "")).lower()
    if target not in PROMOTE_TARGETS:
        return f"Pass parameters {{\"TARGET\": \"staging\"}} or {{\"TARGET\": \"production\"}}."
    if already:
        return "One release per turn: report this one, then a human approves the next step."
    if target == "production" and not re.search(r"\bprod(uction)?\b", human_request.lower()):
        return ("Production needs a human to ask for it in their own message (e.g. '@devops deploy production'). "
                "Report staging and ask for that approval.")
    return ""
