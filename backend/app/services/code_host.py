"""A project's code host: where agents push branches and open merge requests (MRs).

local:  a bare git repository under data/remotes/, with MRs kept in SQLite. CI runs the project's ci_command on a
        fresh checkout of the MR's head commit. A maintainer merges from the platform.
gitlab: a GitLab project over REST v4 with a project-level token, for a bot user with the Developer role. CI results
        are the commit statuses that Jenkins posts. `main` is protected, so a human maintainer merges in GitLab; the
        platform only notices that an MR was merged (sync).

No agent can merge in either mode. Agents push branches with bash, open MRs, read diffs and comment.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from app.config import settings
from app.db import get_conn, new_id, now_iso
from app.services.executor import _local_env

BRANCH_RE = re.compile(r"^(?!-)[A-Za-z0-9._/-]{1,120}$")
GITIGNORE = ".venv/\n__pycache__/\n.pytest_cache/\n*.pyc\n"


class CodeHostError(Exception):
    pass


@dataclass
class MergeRequest:
    iid: int
    title: str
    description: str
    source_branch: str
    target_branch: str
    state: str  # opened | merged | closed
    author: str
    issue_key: str
    url: str
    sha: str
    pipeline: str  # none | running | success | failed
    approved_by: list[str] = field(default_factory=list)
    changes_requested: bool = False
    merged_by: str = ""
    notes: list[dict[str, Any]] = field(default_factory=list)
    pipeline_log: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def line(self) -> str:
        review = "approved by " + ", ".join(self.approved_by) if self.approved_by else (
            "changes requested" if self.changes_requested else "not reviewed")
        return (f"!{self.iid} [{self.state}] {self.title} ({self.source_branch} → {self.target_branch}) · "
                f"CI: {self.pipeline} · {review}")


def remotes_dir() -> Path:
    d = settings.db_file.parent.resolve() / "remotes"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _git_base_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


async def _run(args: list[str], cwd: str | Path, env: dict[str, str] | None = None, timeout: int = 60,
               shell: bool = False) -> tuple[int, str]:
    if shell:
        proc = await asyncio.create_subprocess_shell(args[0], cwd=str(cwd), env=env or _git_base_env(),
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    else:
        proc = await asyncio.create_subprocess_exec(*args, cwd=str(cwd), env=env or _git_base_env(),
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return 124, f"timed out after {timeout}s"
    return proc.returncode or 0, out.decode("utf-8", errors="replace")


def git_env(project: dict[str, Any], author: str) -> dict[str, str]:
    """Environment for an agent's bash on a local server: commits carry the agent's name, pushes authenticate."""
    env = {
        "GIT_AUTHOR_NAME": author,
        "GIT_AUTHOR_EMAIL": "jarvis-agent@localhost",
        "GIT_COMMITTER_NAME": author,
        "GIT_COMMITTER_EMAIL": "jarvis-agent@localhost",
        "GIT_TERMINAL_PROMPT": "0",
    }
    if project.get("git_mode") == "gitlab" and project.get("git_token"):
        # The token reaches git through a credential helper. The agent's shell can still read it: use a bot account
        # with the Developer role only, so it can push branches and open MRs but never merge into protected main.
        env.update({
            "JARVIS_GIT_TOKEN": project["git_token"],
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "credential.helper",
            "GIT_CONFIG_VALUE_0": '!f() { echo username=oauth2; echo "password=$JARVIS_GIT_TOKEN"; }; f',
        })
    return env


# ------------------------------------------------------------------ MR records shared by both modes

def _mr_row(project_id: str, iid: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM merge_requests WHERE project_id = ? AND iid = ?", (project_id, iid)).fetchone()
    return dict(row) if row else None


def _notes(project_id: str, iid: int) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT author, body, kind, created_at FROM mr_notes WHERE project_id = ? AND iid = ? ORDER BY created_at",
            (project_id, iid),
        ).fetchall()
    return [dict(r) for r in rows]


def _add_note(project_id: str, iid: int, author: str, body: str, kind: str = "comment") -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO mr_notes (id, project_id, iid, author, body, kind, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (new_id("note"), project_id, iid, author, body, kind, now_iso()),
        )
        conn.execute("UPDATE merge_requests SET updated_at = ? WHERE project_id = ? AND iid = ?",
                     (now_iso(), project_id, iid))


def _review_state(notes: list[dict[str, Any]]) -> tuple[list[str], bool]:
    """The latest verdict per reviewer counts. A push after a review does not reset it (as in GitLab Free)."""
    latest: dict[str, str] = {}
    for n in notes:
        if n["kind"] in ("approve", "request_changes"):
            latest[n["author"]] = n["kind"]
    return [a for a, k in latest.items() if k == "approve"], any(k == "request_changes" for k in latest.values())


def _record(project_id: str, mr: dict[str, Any]) -> None:
    """Insert or update the platform's record of an MR (the store in local mode, a cache for sync in gitlab mode)."""
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO merge_requests (project_id, iid, title, description, source_branch, target_branch, author,
                                           issue_key, state, url, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(project_id, iid) DO UPDATE SET title = excluded.title, state = excluded.state,
                   url = excluded.url, updated_at = excluded.updated_at""",
            (project_id, mr["iid"], mr["title"], mr.get("description", ""), mr["source_branch"], mr["target_branch"],
             mr.get("author", ""), mr.get("issue_key", ""), mr["state"], mr.get("url", ""), now_iso(), now_iso()),
        )


def issue_key_for(title: str, branch: str, jira_key: str) -> str:
    m = re.search(rf"\b({re.escape(jira_key)}-\d+)\b", f"{title} {branch}", flags=re.IGNORECASE) if jira_key else None
    return m.group(1).upper() if m else ""


# ------------------------------------------------------------------ local mode

class LocalGit:
    mode = "local"

    def __init__(self, project: dict[str, Any]):
        self.project = project
        self.project_id = project["id"]
        self.default_branch = project.get("git_default_branch") or "main"
        self.bare = remotes_dir() / f"{self.project_id}.git"
        self.remote_url = str(self.bare)
        self.web_url = ""
        self.ci_command = project.get("ci_command") or "python3 -m pytest -q"

    async def ensure(self) -> None:
        if not self.bare.exists():
            code, out = await _run(["git", "init", "-q", "--bare", "-b", self.default_branch, str(self.bare)],
                                   cwd=remotes_dir())
            if code:
                raise CodeHostError(f"git init --bare failed: {out}")
        hook = self.bare / "hooks" / "pre-receive"
        if not hook.exists():
            # The local stand-in for a protected branch: only the platform's import and merge may update it.
            hook.write_text(
                "#!/bin/sh\n"
                "while read old new ref; do\n"
                f'  if [ "$ref" = "refs/heads/{self.default_branch}" ] && [ "$JARVIS_ALLOW_PROTECTED" != "1" ]; then\n'
                f'    echo "{self.default_branch} is protected: push a branch and open a merge request"; exit 1\n'
                "  fi\n"
                "done\n",
                encoding="utf-8",
            )
            hook.chmod(0o755)

    async def whoami(self) -> str:
        await self.ensure()
        return f"local repository {self.bare}"

    async def branch_sha(self, branch: str) -> str | None:
        await self.ensure()
        code, out = await _run(["git", "rev-parse", "--verify", "-q", f"refs/heads/{branch}"], cwd=self.bare)
        return out.strip() if code == 0 and out.strip() else None

    async def _empty_branch_error(self, source: str, target: str) -> str:
        """A reason to refuse an MR whose branch brings no commits that the target lacks, or "" when it has some."""
        code, out = await _run(["git", "rev-list", "--count", f"refs/heads/{target}..refs/heads/{source}"], cwd=self.bare)
        if code or out.strip() != "0":
            return ""
        sha = (await self.branch_sha(source) or "")[:7]
        return (f"Branch {source} (at {sha}) has no commits that are not already on {target}: the change is not on the "
                f"branch. Check with `git log --oneline {target}..{source}`; if you committed on {target} locally, "
                f"move the commit onto {source} (git switch {source} && git cherry-pick <sha>, or git branch -f), "
                f"push the branch, then try again.")

    def _to_mr(self, row: dict[str, Any], sha: str = "") -> MergeRequest:
        notes = _notes(self.project_id, row["iid"])
        approved, changes = _review_state(notes)
        return MergeRequest(
            iid=row["iid"], title=row["title"], description=row["description"], source_branch=row["source_branch"],
            target_branch=row["target_branch"], state=row["state"], author=row["author"], issue_key=row["issue_key"],
            url="", sha=sha or row["pipeline_sha"], pipeline=row["pipeline_status"] or "none",
            approved_by=approved, changes_requested=changes, merged_by=row["merged_by"], notes=notes,
            pipeline_log=row["pipeline_log"],
        )

    def _ci_env(self, cwd: Path) -> dict[str, str]:
        """CI uses the toolchain of the first local workspace that has a .venv, as a runner image would provide."""
        with get_conn() as conn:
            dirs = [r[0] for r in conn.execute(
                "SELECT work_dir FROM servers WHERE project_id = ? AND exec_mode = 'local'", (self.project_id,)
            ).fetchall()]
        for d in dirs:
            ws = Path(d).expanduser()
            if (ws / ".venv" / "bin").is_dir():
                env = _local_env(ws)
                break
        else:
            env = _local_env(cwd)
        return {**env, "CI": "true"}

    async def _pipeline(self, row: dict[str, Any]) -> dict[str, Any]:
        """Run CI on the MR's head commit unless it already ran on that commit."""
        sha = await self.branch_sha(row["source_branch"]) or ""
        if row["state"] != "opened" or not sha or sha == row["pipeline_sha"]:
            return row
        with tempfile.TemporaryDirectory(prefix="jarvis-ci-") as tmp:
            code, out = await _run(["git", "clone", "-q", "--branch", row["source_branch"], str(self.bare), tmp],
                                   cwd=remotes_dir())
            if code == 0:
                code, out = await _run([self.ci_command], cwd=tmp, env=self._ci_env(Path(tmp)), timeout=180, shell=True)
                out = f"$ {self.ci_command}\n{out}"
        status = "success" if code == 0 else "failed"
        with get_conn() as conn:
            conn.execute(
                """UPDATE merge_requests SET pipeline_sha = ?, pipeline_status = ?, pipeline_log = ?, updated_at = ?
                   WHERE project_id = ? AND iid = ?""",
                (sha, status, out[-6000:], now_iso(), self.project_id, row["iid"]),
            )
        return {**row, "pipeline_sha": sha, "pipeline_status": status, "pipeline_log": out[-6000:]}

    async def _row(self, iid: int) -> dict[str, Any]:
        row = _mr_row(self.project_id, iid)
        if not row:
            raise CodeHostError(f"MR !{iid} does not exist")
        return row

    async def create_mr(self, source: str, title: str, description: str, author: str, issue_key: str) -> MergeRequest:
        if not BRANCH_RE.match(source):
            raise CodeHostError(f"Invalid branch name: {source}")
        if source == self.default_branch:
            raise CodeHostError(f"Open the MR from a feature branch, not from {self.default_branch}.")
        if not await self.branch_sha(source):
            raise CodeHostError(f"Branch {source} is not on the remote yet. Push it first: git push -u origin {source}")
        if not await self.branch_sha(self.default_branch):
            raise CodeHostError(f"The remote has no {self.default_branch} branch yet. Set the repository up first.")
        if reason := await self._empty_branch_error(source, self.default_branch):
            raise CodeHostError(reason)
        with get_conn() as conn:
            existing = conn.execute(
                "SELECT iid FROM merge_requests WHERE project_id = ? AND source_branch = ? AND state = 'opened'",
                (self.project_id, source),
            ).fetchone()
            if existing:
                return await self.get_mr(existing[0])
            iid = conn.execute("SELECT COALESCE(MAX(iid), 0) + 1 FROM merge_requests WHERE project_id = ?",
                               (self.project_id,)).fetchone()[0]
        _record(self.project_id, {"iid": iid, "title": title, "description": description, "source_branch": source,
                                  "target_branch": self.default_branch, "author": author, "issue_key": issue_key,
                                  "state": "opened"})
        return await self.get_mr(iid)

    async def get_mr(self, iid: int) -> MergeRequest:
        row = await self._pipeline(await self._row(iid))
        return self._to_mr(row)

    async def list_mrs(self, state: str = "opened") -> list[MergeRequest]:
        with get_conn() as conn:
            q = "SELECT * FROM merge_requests WHERE project_id = ?" + ("" if state == "all" else " AND state = ?")
            rows = conn.execute(q + " ORDER BY iid DESC LIMIT 50",
                                (self.project_id,) if state == "all" else (self.project_id, state)).fetchall()
        return [self._to_mr(await self._pipeline(dict(r))) for r in rows]

    async def diff(self, iid: int) -> str:
        row = await self._row(iid)
        rng = f"{row['target_branch']}...{row['source_branch']}"
        _, stat = await _run(["git", "diff", "--stat", rng], cwd=self.bare)
        code, out = await _run(["git", "diff", rng], cwd=self.bare)
        if code:
            raise CodeHostError(out)
        return (stat + "\n" + out)[:14000]

    async def changed_files(self, iid: int) -> list[str]:
        """Paths the MR changes (added, modified, deleted or renamed), against the merge base."""
        row = await self._row(iid)
        code, out = await _run(["git", "diff", "--name-only", "--no-renames",
                                f"{row['target_branch']}...{row['source_branch']}"], cwd=self.bare)
        if code:
            raise CodeHostError(out)
        return [line for line in out.splitlines() if line.strip()]

    async def read_file(self, path: str, ref: str, limit: int = 14000) -> str:
        if path.startswith("-") or ".." in path.split("/") or (ref or "").startswith("-"):
            raise CodeHostError("Invalid path")
        code, out = await _run(["git", "show", f"{ref or self.default_branch}:{path.lstrip('/')}"], cwd=self.bare)
        if code:
            raise CodeHostError(out.strip() or f"{path} not found at {ref}")
        return out[:limit]

    async def list_files(self, prefix: str, ref: str) -> list[str]:
        """Paths of the files under prefix at ref (a branch name)."""
        if prefix.startswith("-") or ".." in prefix.split("/") or (ref or "").startswith("-"):
            raise CodeHostError("Invalid path")
        code, out = await _run(["git", "ls-tree", "-r", "--name-only", ref or self.default_branch, "--",
                                prefix.strip("/")], cwd=self.bare)
        if code:
            raise CodeHostError(out.strip() or f"{ref} not found")
        return [line for line in out.splitlines() if line.strip()]

    async def comment(self, iid: int, author: str, body: str) -> None:
        await self._row(iid)
        _add_note(self.project_id, iid, author, body)

    async def review(self, iid: int, author: str, verdict: str, body: str) -> str:
        row = await self._row(iid)
        if row["state"] != "opened":
            raise CodeHostError(f"MR !{iid} is {row['state']}")
        if verdict == "approve" and (reason := await self._empty_branch_error(row["source_branch"], row["target_branch"])):
            raise CodeHostError(f"Cannot approve MR !{iid}: it changes nothing. {reason} Request changes instead.")
        _add_note(self.project_id, iid, author, body, kind=verdict)
        return "approved" if verdict == "approve" else "changes requested"

    async def merge(self, iid: int, by: str) -> MergeRequest:
        row = await self._pipeline(await self._row(iid))
        if row["state"] != "opened":
            raise CodeHostError(f"MR !{iid} is already {row['state']}")
        if row["pipeline_status"] != "success":
            raise CodeHostError(f"CI must pass before merging (MR !{iid} pipeline: {row['pipeline_status'] or 'none'}).")
        if reason := await self._empty_branch_error(row["source_branch"], row["target_branch"]):
            raise CodeHostError(f"Nothing to merge in MR !{iid}. {reason}")
        env = {**_git_base_env(), "GIT_AUTHOR_NAME": by, "GIT_AUTHOR_EMAIL": "maintainer@localhost",
               "GIT_COMMITTER_NAME": by, "GIT_COMMITTER_EMAIL": "maintainer@localhost", "JARVIS_ALLOW_PROTECTED": "1"}
        tmp = tempfile.mkdtemp(prefix="jarvis-merge-")
        try:
            steps = [
                ["git", "clone", "-q", "--branch", row["target_branch"], str(self.bare), tmp],
                ["git", "-C", tmp, "fetch", "-q", "origin", row["source_branch"]],
                ["git", "-C", tmp, "merge", "--no-ff", "-m",
                 f"Merge branch '{row['source_branch']}' into '{row['target_branch']}'\n\n"
                 f"{row['title']}\nSee merge request !{iid}", "FETCH_HEAD"],
                ["git", "-C", tmp, "push", "-q", "origin", row["target_branch"]],
            ]
            for args in steps:
                code, out = await _run(args, cwd=remotes_dir(), env=env)
                if code:
                    raise CodeHostError(
                        "Merge conflict: the author must merge main into the branch and push again.\n" + out
                        if "CONFLICT" in out else f"{' '.join(args[:4])} failed: {out}"
                    )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        with get_conn() as conn:
            conn.execute("UPDATE merge_requests SET state = 'merged', merged_by = ?, updated_at = ? "
                         "WHERE project_id = ? AND iid = ?", (by, now_iso(), self.project_id, iid))
        _add_note(self.project_id, iid, by, f"Merged into {row['target_branch']}.", kind="system")
        return await self.get_mr(iid)

    async def sync(self) -> list[MergeRequest]:
        return []  # merges happen on the platform, which reacts to them directly


# ------------------------------------------------------------------ GitLab mode

class RestGitLab:
    mode = "gitlab"

    def __init__(self, project: dict[str, Any]):
        self.project = project
        self.project_id = project["id"]
        base = (project.get("git_base_url") or "").rstrip("/")
        path = (project.get("git_project_path") or "").strip("/")
        token = project.get("git_token") or ""
        if not (base and path and token):
            raise CodeHostError("GitLab needs a base URL, a project path and a token (Code settings).")
        self.base, self.path, self.token = base, path, token
        self.api = f"{base}/api/v4/projects/{quote(path, safe='')}"
        self.default_branch = project.get("git_default_branch") or "main"
        self.remote_url = f"{base}/{path}.git"
        self.web_url = f"{base}/{path}"

    async def _req(self, method: str, url: str, **kw: Any) -> Any:
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.request(method, url if url.startswith("http") else self.api + url,
                                            headers={"PRIVATE-TOKEN": self.token}, **kw)
        except httpx.HTTPError as exc:
            raise CodeHostError(f"GitLab unreachable: {exc}") from exc
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("message") or resp.json().get("error") or resp.text
            except ValueError:
                detail = resp.text
            raise CodeHostError(f"GitLab {method} {url} → {resp.status_code}: {str(detail)[:400]}")
        return resp.json() if "json" in resp.headers.get("content-type", "") else resp.text

    async def whoami(self) -> str:
        user = await self._req("GET", f"{self.base}/api/v4/user")
        proj = await self._req("GET", "")
        if not proj:
            raise CodeHostError(f"Project {self.path} not found or not visible to this token")
        access = (proj.get("permissions") or {}).get("project_access") or {}
        level = {10: "Guest", 20: "Reporter", 30: "Developer", 40: "Maintainer", 50: "Owner"}.get(
            access.get("access_level"), "member through a group")
        return f"{(user or {}).get('username', '?')} ({level}) on {proj['path_with_namespace']}"

    async def ensure(self) -> None:
        return None

    async def branch_sha(self, branch: str) -> str | None:
        b = await self._req("GET", f"/repository/branches/{quote(branch, safe='')}")
        return b["commit"]["id"] if b else None

    async def _pipeline(self, sha: str) -> str:
        statuses = await self._req("GET", f"/repository/commits/{sha}/statuses") or [] if sha else []
        latest: dict[str, str] = {}
        for s in sorted(statuses, key=lambda s: s.get("created_at") or ""):
            latest[s.get("name") or "ci"] = s.get("status") or ""
        vals = set(latest.values())
        if not vals:
            return "none"
        if vals & {"failed", "canceled"}:
            return "failed"
        if vals & {"pending", "running", "created"}:
            return "running"
        return "success"

    async def _to_mr(self, m: dict[str, Any], detail: bool) -> MergeRequest:
        sha = m.get("sha") or ""
        notes: list[dict[str, Any]] = []
        approved: list[str] = []
        if detail:
            raw = await self._req("GET", f"/merge_requests/{m['iid']}/notes", params={"sort": "asc", "per_page": 30}) or []
            notes = [{"author": n["author"]["username"], "body": n["body"], "created_at": n["created_at"],
                      "kind": "system" if n.get("system") else "comment"} for n in raw]
            appr = await self._req("GET", f"/merge_requests/{m['iid']}/approvals") or {}
            approved = [a["user"]["username"] for a in appr.get("approved_by", [])]
        jira_key = self.project.get("jira_project_key") or ""
        return MergeRequest(
            iid=m["iid"], title=m["title"], description=m.get("description") or "", source_branch=m["source_branch"],
            target_branch=m["target_branch"], state=m["state"], author=(m.get("author") or {}).get("username", ""),
            issue_key=issue_key_for(m["title"], m["source_branch"], jira_key), url=m.get("web_url", ""), sha=sha,
            pipeline=await self._pipeline(sha), approved_by=approved,
            changes_requested=any(n["body"].startswith("**Changes requested**") for n in notes[-5:]),
            merged_by=((m.get("merged_by") or {}).get("username", "")), notes=notes,
        )

    async def create_mr(self, source: str, title: str, description: str, author: str, issue_key: str) -> MergeRequest:
        if not BRANCH_RE.match(source) or source == self.default_branch:
            raise CodeHostError(f"Open the MR from a feature branch (got {source}).")
        if not await self.branch_sha(source):
            raise CodeHostError(f"Branch {source} is not on GitLab yet. Push it first: git push -u origin {source}")
        existing = await self._req("GET", "/merge_requests", params={"state": "opened", "source_branch": source}) or []
        m = existing[0] if existing else await self._req("POST", "/merge_requests", json={
            "source_branch": source, "target_branch": self.default_branch, "title": title,
            "description": f"{description}\n\n_Opened by {author} via Jarvis._", "remove_source_branch": True,
        })
        mr = await self._to_mr(m, detail=True)
        _record(self.project_id, {**mr.to_dict(), "issue_key": issue_key or mr.issue_key})
        return mr

    async def get_mr(self, iid: int) -> MergeRequest:
        m = await self._req("GET", f"/merge_requests/{iid}")
        if not m:
            raise CodeHostError(f"MR !{iid} does not exist")
        return await self._to_mr(m, detail=True)

    async def list_mrs(self, state: str = "opened") -> list[MergeRequest]:
        ms = await self._req("GET", "/merge_requests", params={"state": state, "per_page": 20}) or []
        return list(await asyncio.gather(*(self._to_mr(m, detail=False) for m in ms)))

    async def diff(self, iid: int) -> str:
        files = await self._req("GET", f"/merge_requests/{iid}/diffs", params={"per_page": 50})
        if files is None:
            raise CodeHostError(f"MR !{iid} does not exist")
        parts = [f"--- {f['old_path']}\n+++ {f['new_path']}\n{f['diff']}" for f in files]
        return "\n".join(parts)[:14000] or "(no changes)"

    async def changed_files(self, iid: int) -> list[str]:
        files = await self._req("GET", f"/merge_requests/{iid}/diffs", params={"per_page": 100})
        if files is None:
            raise CodeHostError(f"MR !{iid} does not exist")
        return sorted({p for f in files for p in (f.get("old_path"), f.get("new_path")) if p})

    async def read_file(self, path: str, ref: str, limit: int = 14000) -> str:
        out = await self._req("GET", f"/repository/files/{quote(path.lstrip('/'), safe='')}/raw",
                              params={"ref": ref or self.default_branch})
        if out is None:
            raise CodeHostError(f"{path} not found at {ref or self.default_branch}")
        return (out if isinstance(out, str) else json.dumps(out))[:limit]

    async def list_files(self, prefix: str, ref: str) -> list[str]:
        out = await self._req("GET", "/repository/tree", params={"path": prefix.strip("/"), "ref": ref or
                                                                 self.default_branch, "recursive": "true",
                                                                 "per_page": 100})
        return [e["path"] for e in out or [] if isinstance(e, dict) and e.get("type") == "blob"]

    async def comment(self, iid: int, author: str, body: str) -> None:
        await self._req("POST", f"/merge_requests/{iid}/notes", json={"body": f"{body}\n\n— {author}"})

    async def review(self, iid: int, author: str, verdict: str, body: str) -> str:
        head = "**Approved**" if verdict == "approve" else "**Changes requested**"
        await self._req("POST", f"/merge_requests/{iid}/notes", json={"body": f"{head}\n\n{body}\n\n— {author}"})
        if verdict == "approve":
            try:
                await self._req("POST", f"/merge_requests/{iid}/approve")
            except CodeHostError as exc:  # e.g. the bot authored the MR and self-approval is off
                return f"review comment posted; GitLab approval not recorded ({exc})"
            return "approved"
        return "changes requested"

    async def merge(self, iid: int, by: str) -> MergeRequest:
        raise CodeHostError(f"main is protected: a Maintainer merges this MR in GitLab ({self.web_url}/-/merge_requests/{iid}).")

    async def sync(self) -> list[MergeRequest]:
        """Look at MRs the platform opened that are still open; return the ones GitLab has merged since."""
        with get_conn() as conn:
            rows = conn.execute("SELECT iid, issue_key FROM merge_requests WHERE project_id = ? AND state = 'opened'",
                                (self.project_id,)).fetchall()
        merged = []
        for r in rows:
            m = await self._req("GET", f"/merge_requests/{r['iid']}")
            if not m or m["state"] == "opened":
                continue
            with get_conn() as conn:
                conn.execute("UPDATE merge_requests SET state = ?, merged_by = ?, updated_at = ? "
                             "WHERE project_id = ? AND iid = ?",
                             (m["state"], (m.get("merged_by") or {}).get("username", ""), now_iso(),
                              self.project_id, r["iid"]))
            if m["state"] == "merged":
                mr = await self._to_mr(m, detail=False)
                mr.issue_key = r["issue_key"] or mr.issue_key
                merged.append(mr)
        return merged


def code_host_for(project: dict[str, Any]) -> LocalGit | RestGitLab:
    if project.get("git_mode") == "none":  # a project made without a repository (product verification)
        raise CodeHostError("This project has no repository")
    if (project.get("git_mode") or "local") == "gitlab":
        return RestGitLab(project)
    return LocalGit(project)


# ------------------------------------------------------------------ connecting server workspaces to the repository

SANDBOX_STARTS = 3  # Kata VMs started at once; each one boots a VM, so more at once only queues on the node


async def setup_sandboxes(servers: list[dict[str, Any]]) -> list[str]:
    """Create (or resume) and provision every sandbox server, a few at a time. One report line each."""
    from app.services import sandbox

    gate = asyncio.Semaphore(SANDBOX_STARTS)

    async def one(s: dict[str, Any]) -> str:
        async with gate:
            try:
                return await sandbox.setup(s)
            except sandbox.SandboxError as exc:
                return f"{s['name']}: {exc}"

    return list(await asyncio.gather(*(one(s) for s in servers if s["exec_mode"] == "sandbox")))


def _project_servers(project_id: str) -> tuple[dict[str, Any], list[dict[str, Any]], str | None]:
    with get_conn() as conn:
        project = dict(conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone())
        servers = [dict(r) for r in conn.execute("SELECT * FROM servers WHERE project_id = ?", (project_id,))]
        dev = conn.execute("SELECT default_server_id FROM agent_configs WHERE project_id = ? AND role = 'DEV' LIMIT 1",
                           (project_id,)).fetchone()
    seed = next((s["work_dir"] for s in servers if dev and s["id"] == dev[0] and s["exec_mode"] == "local"), None)
    return project, servers, seed


async def start_workspaces(project_id: str) -> list[str]:
    """Every workspace of a project ready to work in: local folders cloned, sandboxes created and provisioned.
    A project without a repository (product verification) gets its sandboxes only."""
    project, servers, seed = _project_servers(project_id)
    if project.get("git_mode") == "none":
        return await setup_sandboxes(servers)
    return await setup_workspaces(project, servers, seed)


async def setup_workspaces(project: dict[str, Any], servers: list[dict[str, Any]], seed_dir: str | None) -> list[str]:
    """Make every local server's workspace a clone of the project repository.

    If the repository has no default branch yet, the seed workspace (the DEV agent's) is committed and pushed as its
    first commit. Workspaces that already hold a git repo get `origin` pointed at the repository. A workspace with
    files but no git is left alone: cloning over it could lose work.
    """
    host = code_host_for(project)
    await host.ensure()
    env = {**_git_base_env(), **git_env(project, "Jarvis platform"), "JARVIS_ALLOW_PROTECTED": "1"}
    report: list[str] = []
    branch = host.default_branch
    dirs: dict[str, list[str]] = {}
    for s in servers:
        if s["exec_mode"] == "local":
            dirs.setdefault(str(Path(s["work_dir"]).expanduser().resolve()), []).append(s["name"])
    # workspace sandboxes clone for themselves: platform git over app.git_http, GitLab straight from GitLab
    report.extend(await setup_sandboxes(servers))

    async def git(*args: str, cwd: str) -> tuple[int, str]:
        return await _run(["git", *args], cwd=cwd, env=env, timeout=120)

    ordered = sorted(dirs, key=lambda d: d != (str(Path(seed_dir).resolve()) if seed_dir else ""))
    for d in ordered:
        names = ", ".join(dirs[d])
        path = Path(d)
        if (path / ".git").exists():
            code, _ = await git("remote", "get-url", "origin", cwd=d)
            await git("remote", "set-url" if code == 0 else "add", "origin", host.remote_url, cwd=d)
            report.append(f"{names}: already a git repo, origin → {host.remote_url}")
            if not await host.branch_sha(branch):
                report.append(f"{names}: the remote has no {branch} yet and the bot cannot push to it. Push it once as a "
                              f"maintainer: git -C {d} push -u origin {branch}")
            continue
        has_main = bool(await host.branch_sha(branch))
        files = [p for p in path.iterdir() if p.name not in (".venv",)] if path.exists() else []
        if not has_main and files:
            if not (path / ".gitignore").exists():
                (path / ".gitignore").write_text(GITIGNORE, encoding="utf-8")
            for args in (("init", "-q", "-b", branch), ("add", "-A"), ("commit", "-q", "-m", "Initial import"),
                         ("remote", "add", "origin", host.remote_url), ("push", "-q", "-u", "origin", branch)):
                code, out = await git(*args, cwd=d)
                if code:
                    raise CodeHostError(f"{names}: git {' '.join(args)} failed: {out}")
            report.append(f"{names}: imported as the first commit of {branch} and pushed")
        elif has_main and not files:
            path.mkdir(parents=True, exist_ok=True)
            code, out = await _run(["git", "clone", "-q", host.remote_url, d], cwd=path.parent, env=env, timeout=120)
            if code:
                raise CodeHostError(f"{names}: clone failed: {out}")
            report.append(f"{names}: cloned {branch}")
        elif has_main:
            report.append(f"{names}: skipped, it has files but no git repo; empty it or clone by hand")
        else:
            report.append(f"{names}: skipped, nothing to import yet")
    return report
