"""The platform's own CI ("Platform build", CI provider `builtin`): what the Jenkins jobs do, run by the platform with
Docker on the machine it runs on. No CI server, no jobs, no Jenkinsfiles in the repository.

Three kinds of build, each one a row of the `builds` table with its log:
- mr: one merge request head. Clone the commit, run the test command in the test image, and post the result on the
  commit as GitLab status "jarvis-ci" (the merge request shows it; the REVIEWER gate reads it). Started for every new
  head (services/mr_ci.py) and when an agent opens a merge request.
- ci: one commit of the default branch, after a merge (or the first build of a new project). Test, build the image
  <key>-app:<sha7> (with a registry, i.e. ArgoCD, also push it), then set that version in the GitOps overlays of the
  environments deployed by CI; ArgoCD or the Docker deployer (services/docker_cd.py) rolls it out.
- release: one environment's version set in another's overlay (deploy.release checked the rules first).

The steps are plain commands (git, docker run, docker build), in a temporary folder that is removed afterwards. Tests run
as the platform's own user, in the test image, on Docker's default network (they may download packages). One build at a
time per project for ci and release (they change the GitOps repository in order); merge request builds run beside them,
at most settings.build_parallel at once. A build cut off by a restart is marked failed when the platform starts.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from app.config import settings
from app.db import get_conn, new_id, now_iso

log = logging.getLogger(__name__)

STATUS_NAME = "jarvis-ci"
LOG_LIMIT = 60_000  # characters kept per build (the end)
STEP_SECONDS = {"clone": 120, "test": 900, "build": 900, "push": 300}


class BuildError(Exception):
    pass


_locks: dict[str, asyncio.Lock] = {}
_tasks: set[asyncio.Task] = set()
_slots: asyncio.Semaphore | None = None


def is_builtin(cfg: dict[str, Any] | None) -> bool:
    return (cfg or {}).get("ci") == "builtin"


def _ctx(cfg: dict[str, Any]) -> dict[str, Any]:
    return (cfg.get("pipeline") or {}).get("ctx") or {}


# ------------------------------------------------------------------------------------------------ rows

def _insert(project_id: str, kind: str, ref: str, sha: str, title: str) -> dict[str, Any]:
    row = {"id": new_id("bld"), "project_id": project_id, "kind": kind, "ref": ref, "sha": sha, "title": title,
           "state": "queued", "detail": "", "log": "", "created_at": now_iso(), "started_at": "", "finished_at": ""}
    with get_conn() as conn:
        number = conn.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM builds WHERE project_id = ?",
                              (project_id,)).fetchone()[0]
        row["number"] = number
        conn.execute(f"INSERT INTO builds ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
                     list(row.values()))
    return row


def _update(build_id: str, **fields: Any) -> None:
    with get_conn() as conn:
        conn.execute(f"UPDATE builds SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                     [*fields.values(), build_id])


def list_builds(project_id: str, limit: int = 8) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT id, number, kind, ref, sha, title, state, detail, created_at, started_at, "
                            "finished_at FROM builds WHERE project_id = ? ORDER BY number DESC LIMIT ?",
                            (project_id, limit)).fetchall()
    return [dict(r) for r in rows]


def get_build(project_id: str, number: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM builds WHERE project_id = ? AND number = ?", (project_id, number)).fetchone()
    return dict(row) if row else None


def log_for(project_id: str, sha: str) -> str:
    """The log of the latest merge request build of this commit (mr_get shows its end to the agents)."""
    if not project_id or not sha:
        return ""
    with get_conn() as conn:
        row = conn.execute("SELECT log FROM builds WHERE project_id = ? AND sha = ? AND kind = 'mr' "
                           "ORDER BY number DESC LIMIT 1", (project_id, sha)).fetchone()
    return row[0] if row else ""


def fail_unfinished() -> None:
    """At start: builds the last process left queued or running cannot finish any more."""
    with get_conn() as conn:
        conn.execute("UPDATE builds SET state = 'failed', detail = 'cut off: the platform restarted', "
                     "finished_at = ? WHERE state IN ('queued', 'running')", (now_iso(),))


# ------------------------------------------------------------------------------------------------ steps

class _Run:
    """One build's log and commands. Secrets (the GitLab token) never reach the log."""

    def __init__(self, build: dict[str, Any], secret: str):
        self.build, self.secret, self.text = build, secret, ""

    def say(self, line: str) -> None:
        self.text += (line.replace(self.secret, "***") if self.secret else line) + "\n"
        if len(self.text) > LOG_LIMIT:
            self.text = "…(start of the log cut)\n" + self.text[-LOG_LIMIT:]

    def save(self) -> None:
        _update(self.build["id"], log=self.text)

    async def sh(self, step: str, *argv: str, cwd: str | None = None) -> None:
        shown = " ".join(argv)
        self.say(f"$ {shown}")
        out = await _exec(argv, cwd, STEP_SECONDS.get(step, 600))
        self.say(out[1].rstrip())
        self.save()
        if out[0] != 0:
            raise BuildError(f"{step} failed (exit {out[0]})")


async def _exec(argv: tuple[str, ...] | list[str], cwd: str | None, timeout: float) -> tuple[int, str]:
    """(exit code, output with stderr). Monkeypatched in the tests."""
    try:
        proc = await asyncio.create_subprocess_exec(*argv, cwd=cwd, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT,
                                                    env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except FileNotFoundError:
        return 127, f"{argv[0]}: not installed where the platform runs"
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return 124, f"timed out after {timeout:.0f}s"
    return proc.returncode or 0, out.decode(errors="replace")


def clone_url(project: dict[str, Any]) -> tuple[str, str]:
    """(URL git clones from, with the project's token; the token)."""
    base = (project.get("git_base_url") or "").rstrip("/")
    token = project.get("git_token") or ""
    scheme, rest = base.split("://", 1) if "://" in base else ("http", base)
    return f"{scheme}://oauth2:{token}@{rest}/{project['git_project_path']}.git", token


async def _checkout(run: _Run, project: dict[str, Any], sha: str, work: Path) -> str:
    url, _ = clone_url(project)
    await run.sh("clone", "git", "clone", "-q", "--no-checkout", url, str(work / "src"))
    await run.sh("clone", "git", "-C", str(work / "src"), "checkout", "-q", sha)
    code, out = await _exec(["git", "-C", str(work / "src"), "rev-parse", "--short=7", "HEAD"], None, 30)
    tag = out.strip()
    if code != 0 or not tag:
        raise BuildError("the commit could not be read")
    code, out = await _exec(["git", "-C", str(work / "src"), "log", "-1", "--format=%h  %an: %s"], None, 30)
    run.say(out.strip())
    return tag


async def _test(run: _Run, ctx: dict[str, Any], work: Path) -> None:
    src = str(work / "src")
    await run.sh("test", "docker", "run", "--rm", "-v", f"{src}:{src}", "-w", src,
                 "--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp",
                 ctx.get("test_image") or "python:3.13-slim", "sh", "-c", ctx.get("test_command") or "true")


async def _image(run: _Run, ctx: dict[str, Any], work: Path, tag: str) -> str:
    dockerfile = ctx.get("dockerfile") or "Dockerfile"
    context = str((work / "src" / dockerfile).parent)
    image = f"{ctx.get('image') or 'app'}:{tag}"
    registry = ctx.get("registry") or ""
    tags = ["-t", image] + (["-t", f"{registry}/{image}"] if registry else [])
    await run.sh("build", "docker", "build", "-q", "-f", str(work / "src" / dockerfile), *tags, context)
    if registry:
        await run.sh("push", "docker", "push", "-q", f"{registry}/{image}")
    return image


async def post_status(project: dict[str, Any], sha: str, state: str, description: str) -> None:
    """The jarvis-ci commit status on GitLab, best effort."""
    from app.services.code_host import CodeHostError, RestGitLab

    try:
        await RestGitLab(project).post_status(sha, state, STATUS_NAME, description)
    except CodeHostError as exc:  # best effort, as in the Jenkinsfiles: the build decides, not GitLab
        log.warning("%s: status %s on %s not posted: %s", project["key"], state, sha[:7], exc)


# ------------------------------------------------------------------------------------------------ builds

async def _mr_build(project: dict[str, Any], cfg: dict[str, Any], build: dict[str, Any]) -> None:
    await post_status(project, build["sha"], "running", f"build #{build['number']}: testing")
    run = _Run(build, clone_url(project)[1])
    with tempfile.TemporaryDirectory(prefix=f"build-{project['key'].lower()}-") as tmp:
        try:
            await _checkout(run, project, build["sha"], Path(tmp))
            await _test(run, _ctx(cfg), Path(tmp))
            state, detail = "success", "tests passed"
        except BuildError as exc:
            state, detail = "failed", str(exc)
    run.say(f"== {state}: {detail}")
    _update(build["id"], state=state, detail=detail, log=run.text, finished_at=now_iso())
    await post_status(project, build["sha"], "success" if state == "success" else "failed",
                  f"build #{build['number']}: {detail}")


async def _ci_build(project: dict[str, Any], cfg: dict[str, Any], build: dict[str, Any]) -> None:
    from app.services import environments
    from app.services.deploy import auto_envs

    run = _Run(build, clone_url(project)[1])
    ctx = _ctx(cfg)
    with tempfile.TemporaryDirectory(prefix=f"build-{project['key'].lower()}-") as tmp:
        try:
            tag = await _checkout(run, project, build["sha"], Path(tmp))
            await _test(run, ctx, Path(tmp))
            state, detail = "success", "tests passed"
            if ctx.get("has_cd"):
                image = await _image(run, ctx, Path(tmp), tag)
                names = [e["name"] for e in auto_envs(cfg)]
                if names:
                    sha = await asyncio.to_thread(environments.set_versions, cfg, names, tag,
                                                  f"ci: deploy {tag} to {', '.join(names)} (build #{build['number']})")
                    run.say(f"GitOps {sha}: {', '.join(names)} -> {tag}")
                detail = f"{image} built" + (f", deployed to {', '.join(names)}" if names else "")
        except (BuildError, environments.EnvError) as exc:
            state, detail = "failed", str(exc)
    run.say(f"== {state}: {detail}")
    _update(build["id"], state=state, detail=detail, log=run.text, finished_at=now_iso())


def _lock(project_id: str) -> asyncio.Lock:
    return _locks.setdefault(project_id, asyncio.Lock())


def _slot() -> asyncio.Semaphore:
    global _slots
    if _slots is None:
        _slots = asyncio.Semaphore(max(1, settings.build_parallel))
    return _slots


async def _run(project: dict[str, Any], cfg: dict[str, Any], build: dict[str, Any], ordered: bool) -> None:
    fn = _ci_build if build["kind"] == "ci" else _mr_build
    try:
        async with _slot():
            if ordered:
                async with _lock(project["id"]):
                    _update(build["id"], state="running", started_at=now_iso())
                    await fn(project, cfg, build)
            else:
                _update(build["id"], state="running", started_at=now_iso())
                await fn(project, cfg, build)
    except Exception as exc:  # noqa: BLE001 - a build that breaks is shown as failed, with why
        log.exception("build %s of %s", build["number"], project["key"])
        _update(build["id"], state="failed", detail=f"platform error: {exc}"[:500], finished_at=now_iso())
        if build["kind"] == "mr":
            await post_status(project, build["sha"], "failed", f"build #{build['number']}: platform error")


def _background(coro: Any) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


def start_mr(project: dict[str, Any], cfg: dict[str, Any], sha: str, branch: str) -> dict[str, Any]:
    build = _insert(project["id"], "mr", branch, sha[:40], f"MR test of {branch} @ {sha[:7]}")
    _background(_run(project, cfg, build, ordered=False))
    return build


def start_ci(project: dict[str, Any], cfg: dict[str, Any], sha: str) -> dict[str, Any]:
    build = _insert(project["id"], "ci", project.get("git_default_branch") or "main", sha[:40],
                    f"CI of {sha[:7]}: test, build" + (", deploy" if _ctx(cfg).get("has_cd") else ""))
    _background(_run(project, cfg, build, ordered=True))
    return build


async def release(project_id: str, cfg: dict[str, Any], source: str, target: str, tag: str, by: str) -> dict[str, Any]:
    """Set <tag> (what <source> runs, checked by deploy.release) in <target>'s overlay. Returns the build row."""
    from app.services import environments

    build = _insert(project_id, "release", f"{source} -> {target}", tag, f"Release {tag}: {source} -> {target}{by}")
    async with _lock(project_id):
        _update(build["id"], state="running", started_at=now_iso())
        try:
            current = await asyncio.to_thread(environments.read_tag, cfg, source)
            if current != tag:
                raise BuildError(f"{source} now runs {current or 'nothing'}, not {tag}: refusing")
            sha = await asyncio.to_thread(environments.set_versions, cfg, [target], tag,
                                          f"release: promote {tag} from {source} to {target} (build #{build['number']})")
            state, detail = "success", f"GitOps {sha}: {target} -> {tag}"
        except (BuildError, environments.EnvError) as exc:
            state, detail = "failed", str(exc)
    _update(build["id"], state=state, detail=detail, log=f"{detail}\n", finished_at=now_iso())
    return {**build, "state": state, "detail": detail}
