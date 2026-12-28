"""Setting up a new project after its rows are written, step by step, so the creation form can show each one.

The project, its people and agents (and with CD its GitOps base and environments) are made before the request
returns. The rest runs here: ArgoCD's repository and ApplicationSet, listing the MCP tools, the Jenkins credential
and jobs, the merge request that brings the Jenkinsfiles into the repository, and the sandboxes. Each step has a state (pending, running, done, failed,
skipped), a line saying what happened, sometimes a link, and can be run again. What only a person can do (merge the
pipeline merge request) is listed as "todo".

The state lives in this process: after a restart a project shows no setup (its tools are all there by then).
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from app.config import settings
from app.db import get_conn, now_iso

log = logging.getLogger(__name__)

STEPS = [
    ("repos", "GitLab: group, repositories and starter app"),
    ("project", "Project, members and agents"),
    ("gitops", "GitOps repository: base and environments"),
    ("argocd", "ArgoCD: repository and ApplicationSet"),
    ("tools", "MCP tools: list their functions"),
    ("jenkins", "Jenkins: credential and jobs"),
    ("pipeline_mr", "GitLab: merge request with the Jenkinsfiles"),
    ("build", "First build of the default branch (the platform's own CI)"),
    ("sandboxes", "Sandboxes: one per agent"),
]
RETRYABLE = {"argocd", "tools", "jenkins", "pipeline_mr", "build", "sandboxes"}

_runs: dict[str, dict[str, Any]] = {}
_tasks: set[asyncio.Task] = set()


def _project(project_id: str) -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if not row:
        raise LookupError("Project not found")
    return dict(row)


def _cfg(project: dict[str, Any]) -> dict[str, Any]:
    return json.loads(project.get("deploy_json") or "{}") if project.get("deploy_json") else {}


def status(project_id: str) -> dict[str, Any]:
    run = _runs.get(project_id)
    if not run:
        return {"state": "none", "steps": [], "todo": []}
    states = {s["state"] for s in run["steps"]}
    run["state"] = "running" if states & {"pending", "running"} else ("failed" if "failed" in states else "done")
    return run


def _step(project_id: str, step_id: str) -> dict[str, Any]:
    return next(s for s in _runs[project_id]["steps"] if s["id"] == step_id)


def _set(project_id: str, step_id: str, state: str, detail: str = "", link: str = "") -> None:
    s = _step(project_id, step_id)
    s.update(state=state, detail=detail, link=link or s.get("link", ""),
             **({"started_at": now_iso()} if state == "running" else {}),
             **({"finished_at": now_iso()} if state in ("done", "failed", "skipped") else {}))


def done_todo(project_id: str, key: str) -> None:
    """Something left for a person was done (seen elsewhere, e.g. the pipeline merge request merged)."""
    if project_id in _runs:
        _todo(project_id, key, None)


def _todo(project_id: str, key: str, text: str | None, link: str = "") -> None:
    todo = [t for t in _runs[project_id]["todo"] if t["key"] != key]
    if text:
        todo.append({"key": key, "text": text, "link": link})
    _runs[project_id]["todo"] = todo


# ------------------------------------------------------------------------------------------------- the steps

def argocd_auth(project_id: str) -> str:
    """The Authorization header of the project's ArgoCD API token, if it was given."""
    with get_conn() as conn:
        tool = conn.execute("SELECT headers_json FROM project_tools WHERE project_id = ? AND provider = 'argocd'",
                            (project_id,)).fetchone()
    return json.loads(tool[0] or "{}").get("Authorization", "") if tool else ""


async def _argocd(project_id: str) -> tuple[str, str]:
    from app.services import argocd

    project = _project(project_id)
    cfg = _cfg(project)
    auth = argocd_auth(project_id)
    if not auth:
        raise RuntimeError("no ArgoCD API token on the project")
    url = cfg["argocd_url"]
    name = argocd.appset_name(cfg, project["key"])
    await argocd.check(url, auth, name)
    repo = argocd.repo_url(cfg, project.get("git_base_url") or "")
    await argocd.put_repository(url, auth, repo, project["git_token"])
    how = await argocd.put_appset(url, auth, argocd.appset(name, repo, cfg.get("namespace_prefix", "")))
    prefix = cfg.get("namespace_prefix", "")
    return (f"repository {repo} registered; ApplicationSet {name} {how}: one app per overlay "
            f"({prefix}<env> in namespace {prefix}<env>)"), f"{url}/applications"


async def _tools(project_id: str) -> tuple[str, str]:
    from app.services import project_setup

    await project_setup.discover_all(project_id)
    tools = [t for t in project_setup.list_tools(project_id) if t["kind"] == "mcp"]
    listed = [t["name"] for t in tools if t["discovered_tools"]]
    missing = [t["name"] for t in tools if not t["discovered_tools"]]
    if missing:
        raise RuntimeError(f"listed {', '.join(listed) or 'none'}; not reachable yet: {', '.join(missing)} "
                           "(start them, then Retry)")
    return (f"listed {', '.join(listed)}" if listed else "no MCP tools"), ""


async def _jenkins(project_id: str) -> tuple[str, str]:
    from app.services import pipeline, project_setup
    from app.services.deploy import jenkins_auth

    project = _project(project_id)
    cfg = _cfg(project)
    ctx = (cfg.get("pipeline") or {}).get("ctx")
    auth = jenkins_auth(project_id)
    if not auth:
        raise RuntimeError("no Jenkins user and API token on the project")
    url = ctx["jenkins_url"]
    await pipeline.check_jenkins(url, auth)
    done = [f"credential {ctx['credential_id']} {await pipeline.put_credential(url, auth, ctx, project['git_token'])}"]
    files = project_setup.pipeline_files(cfg)
    for job in pipeline.jobs(ctx):
        done.append(f"{job['name']} {await pipeline.put_job(url, auth, job['name'], pipeline.job_xml(ctx, job, files[job['file']]))}")
    return "; ".join(done), url


async def _pipeline_mr(project_id: str) -> tuple[str, str]:
    from app.services import pipeline, project_setup
    from app.services.code_host import RestGitLab

    project = _project(project_id)
    cfg = _cfg(project)
    ctx = cfg["pipeline"]["ctx"]
    files = project_setup.pipeline_files(cfg)
    jobs = "\n".join(f"- `{j['name']}` reads `{j['file']}`: {j['what']}" for j in pipeline.jobs(ctx))
    description = (f"The CI/CD pipeline of {project['name']}, made by Jarvis with the project.\n\n{jobs}\n\n"
                   "The Jenkins jobs already exist and read these files from the default branch: CI starts working "
                   "once this is merged.")
    host = RestGitLab(project)
    mr = await host.propose_files(pipeline.PIPELINE_BRANCH, files, "Add CI pipeline", description, "Jarvis platform")
    if mr is None:
        _todo(project_id, "pipeline_mr", None)
        return f"the Jenkinsfiles are on {host.default_branch}", host.web_url
    _todo(project_id, "pipeline_mr", f"Merge MR !{mr.iid} \"Add CI pipeline\" in GitLab: CI starts working after it.",
          mr.url)
    return f"MR !{mr.iid} opened from {pipeline.PIPELINE_BRANCH}, waiting for a maintainer to merge it", mr.url


async def _build(project_id: str) -> tuple[str, str]:
    """With the platform's own CI there is no pipeline to merge first: build what the default branch holds now (the
    starter app of a new repository), so the environments deployed by CI come up."""
    from app.services import builder
    from app.services.code_host import RestGitLab
    from app.services.deploy import deploy_config

    project = _project(project_id)
    host = RestGitLab(project)
    sha = await host.branch_sha(host.default_branch)
    if not sha:
        return f"nothing to build yet: {host.default_branch} has no commit (the first merge starts CI)", ""
    b = builder.start_ci(project, deploy_config(project) or {}, sha)
    return f"build #{b['number']} of {sha[:7]} started (Deployments shows it)", ""


async def _sandboxes(project_id: str) -> tuple[str, str]:
    from app.services import code_host

    report = await code_host.start_workspaces(project_id)
    bad = [r for r in report if any(w in r.lower() for w in ("error", "failed", "could not", "unavailable", "timed"))]
    if bad:
        raise RuntimeError("; ".join(report))
    return "; ".join(report) or "no sandboxes", ""


RUNNERS = {"argocd": _argocd, "tools": _tools, "jenkins": _jenkins, "pipeline_mr": _pipeline_mr, "build": _build,
           "sandboxes": _sandboxes}


async def run_step(project_id: str, step_id: str) -> None:
    _set(project_id, step_id, "running")
    try:
        detail, link = await RUNNERS[step_id](project_id)
        _set(project_id, step_id, "done", detail, link)
    except Exception as exc:  # noqa: BLE001 - a step that fails is shown with its reason and can be run again
        log.warning("setup %s of %s: %s", step_id, project_id, exc)
        _set(project_id, step_id, "failed", str(exc)[:600])


def _background(coro: Any) -> None:
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def start(project_id: str, gitops_detail: str, repos_detail: str = "") -> dict[str, Any]:
    """Called right after the project is written: the first steps are done, the rest start now."""
    project = _project(project_id)
    own_ci = _cfg(project).get("ci") == "builtin"
    has_pipeline = bool(_cfg(project).get("pipeline")) and not own_ci
    has_argocd = bool(gitops_detail and _cfg(project).get("argocd_url"))
    on_docker = _cfg(project).get("cd") == "docker"
    applies = {"argocd": has_argocd and bool(argocd_auth(project_id)), "tools": True, "jenkins": has_pipeline,
               "pipeline_mr": has_pipeline, "build": own_ci, "sandboxes": settings.start_workspaces_on_create}
    _runs[project_id] = {"state": "running", "started_at": now_iso(), "todo": [], "steps": [
        {"id": sid, "label": label, "state": "pending", "detail": "", "link": ""} for sid, label in STEPS]}
    _set(project_id, "repos", "done" if repos_detail else "skipped", repos_detail or "existing repositories")
    _set(project_id, "project", "done", f"{project['name']} ({project['key']})")
    _set(project_id, "gitops", "done" if gitops_detail else "skipped", gitops_detail or "no CD tool")
    for sid, on in applies.items():
        if not on:
            _set(project_id, sid, "skipped", {
                "sandboxes": "sandboxes start on first use",
                "jenkins": "not used: the platform builds itself" if own_ci else "not part of this project",
                "pipeline_mr": "not used: no Jenkinsfiles to merge" if own_ci else "not part of this project",
                "build": "not part of this project",
                "argocd": "no ArgoCD API token: make the repository and ApplicationSet by hand "
                          "(infra/deploy/README.md)" if has_argocd else (
                              "not used: Docker runs the environments; the platform starts each one's container "
                              "once the first CI build has set its version" if on_docker else "no CD tool"),
            }.get(sid, "not part of this project"))

    async def pipeline_steps() -> None:
        for sid in ("argocd", "tools", "jenkins", "pipeline_mr", "build"):
            if applies[sid]:
                await run_step(project_id, sid)

    _background(pipeline_steps())
    if applies["sandboxes"]:
        _background(run_step(project_id, "sandboxes"))
    return status(project_id)


def start_pipeline(project_id: str) -> dict[str, Any]:
    """For a project given the generated pipeline after it was made (project_setup.adopt_pipeline): only the Jenkins
    jobs and the merge request."""
    _runs[project_id] = {"state": "running", "started_at": now_iso(), "todo": [], "steps": [
        {"id": sid, "label": label, "state": "pending", "detail": "", "link": ""} for sid, label in STEPS
        if sid in ("jenkins", "pipeline_mr")]}

    async def steps() -> None:
        await run_step(project_id, "jenkins")
        await run_step(project_id, "pipeline_mr")

    _background(steps())
    return status(project_id)


def retry(project_id: str, step_id: str) -> dict[str, Any]:
    if project_id not in _runs:
        raise LookupError("This project's setup is not known to this backend (it was restarted)")
    if step_id not in RETRYABLE:
        raise ValueError(f"Step {step_id} cannot be run again")
    if _step(project_id, step_id)["state"] == "running":
        raise ValueError("It is running")
    _background(run_step(project_id, step_id))
    _set(project_id, step_id, "running")
    return status(project_id)
