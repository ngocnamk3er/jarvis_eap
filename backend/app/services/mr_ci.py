"""The platform starts the Jenkins jobs of projects made with a generated pipeline (services/pipeline.py), instead
of a GitLab webhook (which a Developer token cannot create):

- every merge request head that has no CI status yet gets the merge request test job (<mr_job>, with SHA), once the
  default branch holds that job's Jenkinsfile (before "Add CI pipeline" is merged the job has nothing to run);
- every merge noticed in GitLab starts CI (<ci_job>): a ticket's merge request through workspace.on_merged (which
  also notes it in the ticket), any other one (e.g. "Add CI pipeline") directly.

watch() looks every settings.mr_watch_seconds; an agent's mr_create also starts the test job at once. With the
platform's own CI (services/builder.py) the same happens with its builds instead of Jenkins jobs, from the start (there
is no pipeline merge request to wait for).
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from app.config import settings
from app.db import get_conn

log = logging.getLogger(__name__)

_started: set[tuple[str, str]] = set()  # (project id, commit) the test job was started for, by this process
_merged: set[str] = set()  # projects whose default branch has the merge request Jenkinsfile


async def _pipeline_merged(project: dict[str, Any]) -> bool:
    """Whether the default branch has the Jenkinsfile the merge request job reads (asked until it has)."""
    from app.services import pipeline
    from app.services.code_host import CodeHostError, RestGitLab

    if project["id"] in _merged:
        return True
    try:
        host = RestGitLab(project)
        await host.read_file(pipeline.JENKINSFILES["mr"], host.default_branch, limit=1)
    except CodeHostError:
        return False
    _merged.add(project["id"])
    from app.services import setup_run

    setup_run.done_todo(project["id"], "pipeline_mr")  # the setup screen no longer asks for the merge
    return True


def _cfg(project: dict[str, Any]) -> dict[str, Any]:
    return json.loads(project.get("deploy_json") or "{}") if project.get("deploy_json") else {}


def _mr_job(project: dict[str, Any]) -> str:
    return _cfg(project).get("mr_job") or ""


def _watched(project: dict[str, Any]) -> bool:
    """A project whose merge requests and merges the platform builds: a generated Jenkins pipeline, or its own CI."""
    return bool(_mr_job(project)) or _cfg(project).get("ci") == "builtin"


async def test_head(project: dict[str, Any], mr: Any) -> bool:
    """Start the test job for this merge request head unless it has a CI status or was started already."""
    from app.services import builder, pipeline
    from app.services.deploy import deploy_config, jenkins_auth

    if _cfg(project).get("ci") == "builtin":
        if not mr.sha or mr.pipeline != "none" or (project["id"], mr.sha) in _started:
            return False
        _started.add((project["id"], mr.sha))
        # Shown on the MR at once, before the build gets a slot: no "no CI" window after a push.
        await builder.post_status(project, mr.sha, "pending", "queued")
        builder.start_mr(project, deploy_config(project) or {}, mr.sha, mr.source_branch)
        return True
    job = _mr_job(project)
    if not job or not mr.sha or mr.pipeline != "none" or (project["id"], mr.sha) in _started:
        return False
    cfg = deploy_config(project) or {}
    auth = jenkins_auth(project["id"])
    if not auth or not cfg.get("jenkins_url") or not await _pipeline_merged(project):
        return False
    _started.add((project["id"], mr.sha))
    try:
        await pipeline.start_build(cfg["jenkins_url"], auth, job, {"SHA": mr.sha, "BRANCH": mr.source_branch})
    except pipeline.PipelineError as exc:
        _started.discard((project["id"], mr.sha))
        log.warning("%s: could not start %s for !%s: %s", project["key"], job, mr.iid, exc)
        return False
    return True


async def sweep() -> None:
    from app.api.workspace import on_merged
    from app.services.code_host import CodeHostError, RestGitLab
    from app.services.deploy import trigger_ci

    with get_conn() as conn:
        projects = [dict(r) for r in conn.execute("SELECT * FROM projects WHERE git_mode = 'gitlab'")]
    for project in projects:
        if not _watched(project):
            continue
        try:
            host = RestGitLab(project)
            for mr in await host.sync():
                if mr.issue_key:
                    await on_merged(project, mr, mr.merged_by or "a maintainer")
                else:
                    sha = (await host.branch_sha(mr.target_branch) or "")[:7]
                    if sha:
                        await trigger_ci(project, sha)
            for mr in await host.list_mrs("opened"):
                await test_head(project, mr)
        except CodeHostError as exc:
            log.info("%s: merge requests not checked: %s", project["key"], exc)


async def watch() -> None:
    while True:
        await asyncio.sleep(settings.mr_watch_seconds)
        try:
            await sweep()
        except Exception:  # noqa: BLE001 - the watcher keeps going
            log.exception("merge request watcher")
