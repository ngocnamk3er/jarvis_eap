"""A project's code host: where agents push branches and open merge requests (MRs).

The repository lives outside the platform, in GitLab: a GitLab project over REST v4 with a token for a bot with the
Developer role. CI results are the commit statuses that Jenkins posts. `main` is protected, so a human maintainer
merges in GitLab; the platform only notices that an MR was merged (sync). A project made without a repository
(product verification) has git_mode "none" and no code host.

No agent can merge. Agents push branches with bash, open MRs, read diffs and comment.
"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

from app.db import get_conn, new_id, now_iso

CI_STATUS_NAMES = ("jarvis-ci", "jenkins-ci")  # the platform's CI (builder.STATUS_NAME) and the Jenkins MR job

BRANCH_RE = re.compile(r"^(?!-)[A-Za-z0-9._/-]{1,120}$")


class CodeHostError(Exception):
    pass


def _last_verdict(notes: list[dict[str, Any]]) -> str:
    """The latest review verdict in the MR's notes: "approve", "changes" or "" (an approval after a request for
    changes counts, so the MR is not held as "changes requested" forever)."""
    for n in reversed(notes):
        if n["body"].startswith("**Approved**"):
            return "approve"
        if n["body"].startswith("**Changes requested**"):
            return "changes"
    return ""


DIFF_LIMIT = 14000  # characters of an MR diff given to an agent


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


def git_env(project: dict[str, Any], author: str) -> dict[str, str]:
    """Environment for an agent's bash in its sandbox: commits carry the agent's name. Pushes authenticate with the
    credential the sandbox got when it was provisioned (services/sandbox.py), never with a token in the environment."""
    return {
        "GIT_AUTHOR_NAME": author,
        "GIT_AUTHOR_EMAIL": "jarvis-agent@localhost",
        "GIT_COMMITTER_NAME": author,
        "GIT_COMMITTER_EMAIL": "jarvis-agent@localhost",
        "GIT_TERMINAL_PROMPT": "0",
    }


# ------------------------------------------------------------------ the platform's record of MRs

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


# ------------------------------------------------------------------ GitLab mode

def _build_log(project_id: str, sha: str) -> str:
    """The platform's own CI keeps its merge request logs (services/builder.py); Jenkins's are read through its MCP."""
    from app.services.builder import log_for

    return log_for(project_id, sha)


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

    async def changed_file_count(self, source: str) -> int | None:
        """How many files <source> changes against the default branch, as its merge request would show them (GitLab's
        compare from the merge base). 0: an MR from it would be empty. None: GitLab cannot compare them."""
        c = await self._req("GET", "/repository/compare", params={"from": self.default_branch, "to": source})
        return len(c.get("diffs") or []) if isinstance(c, dict) else None

    async def post_status(self, sha: str, state: str, name: str, description: str = "") -> None:
        """Put a CI result on a commit (the platform's own CI; Jenkins posts its own)."""
        await self._req("POST", f"/statuses/{sha}", data={"state": state, "name": name,
                                                          "description": description[:250]})

    async def _pipeline(self, sha: str) -> str:
        """The commit's CI result, from the platform's own statuses only. GitLab puts other statuses on a commit too:
        Auto DevOps (on by default in many GitLabs) makes jobs for a repository without .gitlab-ci.yml, and without a
        GitLab Runner they stay pending forever, which would keep a green MR "running"."""
        statuses = await self._req("GET", f"/repository/commits/{sha}/statuses") or [] if sha else []
        latest: dict[str, str] = {}
        for s in sorted(statuses, key=lambda s: s.get("created_at") or ""):
            if s.get("name") in CI_STATUS_NAMES:
                latest[s["name"]] = s.get("status") or ""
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
        # The list needs the review state too (its badges), so notes and approvals are read for every MR; the
        # list asks for all its MRs at once (list_mrs).
        raw, appr = await asyncio.gather(
            self._req("GET", f"/merge_requests/{m['iid']}/notes", params={"sort": "desc", "per_page": 30}),
            self._req("GET", f"/merge_requests/{m['iid']}/approvals"))
        notes = [{"author": n["author"]["username"], "body": n["body"], "created_at": n["created_at"],
                  "kind": "system" if n.get("system") else "comment"} for n in reversed(raw or [])]
        approved = [a["user"]["username"] for a in (appr or {}).get("approved_by", [])]
        jira_key = self.project.get("jira_project_key") or ""
        return MergeRequest(
            iid=m["iid"], title=m["title"], description=m.get("description") or "", source_branch=m["source_branch"],
            target_branch=m["target_branch"], state=m["state"], author=(m.get("author") or {}).get("username", ""),
            issue_key=issue_key_for(m["title"], m["source_branch"], jira_key), url=m.get("web_url", ""), sha=sha,
            pipeline=await self._pipeline(sha), approved_by=approved,
            changes_requested=_last_verdict(notes) == "changes",
            merged_by=((m.get("merged_by") or {}).get("username", "")), notes=notes if detail else [],
            pipeline_log=_build_log(self.project_id, sha) if detail else "",
        )

    async def create_mr(self, source: str, title: str, description: str, author: str, issue_key: str) -> MergeRequest:
        if not BRANCH_RE.match(source) or source == self.default_branch:
            raise CodeHostError(f"Open the MR from a feature branch (got {source}).")
        if not await self.branch_sha(source):
            raise CodeHostError(f"Branch {source} is not on GitLab yet. Push it first: git push -u origin {source}")
        if await self.changed_file_count(source) == 0:  # GitLab opens an empty MR, and its old head's CI shows green
            main = self.default_branch
            raise CodeHostError(
                f"Branch {source} has nothing to merge: on GitLab it changes no file against {main} (its commits, "
                f"if any, are on {main} already), so its merge request would be empty. Commit your changes on "
                f"{source} and push them, then call mr_create again; `git fetch origin && git diff --stat "
                f"origin/{main}...origin/{source}` shows what GitLab has. If your work is on another branch, open "
                "the merge request from that branch.")
        existing = await self._req("GET", "/merge_requests", params={"state": "opened", "source_branch": source}) or []
        m = existing[0] if existing else await self._req("POST", "/merge_requests", json={
            "source_branch": source, "target_branch": self.default_branch, "title": title,
            # The branch stays after the merge: an agent goes on with the ticket's branch (a fix after review or
            # test), and one GitLab deleted under its clone made `git pull` fail where the agent did not look.
            "description": f"{description}\n\n_Opened by {author} via Jarvis._", "remove_source_branch": False,
        })
        mr = await self._to_mr(m, detail=True)
        _record(self.project_id, {**mr.to_dict(), "issue_key": issue_key or mr.issue_key})
        return mr

    async def propose_files(self, branch: str, files: dict[str, str], title: str, description: str,
                            author: str) -> MergeRequest | None:
        """Commit files to <branch> (made from the default branch, or updated if it is there) and open a merge request
        for them. None when the default branch already has exactly these files. A repository without a default branch
        gets them as its first commit there (GitLab refuses it if the branch is protected for this token)."""
        main = self.default_branch
        if not await self.branch_sha(main):
            actions = [{"action": "create", "file_path": f, "content": c} for f, c in files.items()]
            await self._req("POST", "/repository/commits", json={"branch": main, "commit_message": title,
                                                                 "actions": actions, "author_name": author})
            return None
        on_branch = bool(await self.branch_sha(branch))
        ref = branch if on_branch else main
        actions = []
        for path, content in files.items():
            current = await self._req("GET", f"/repository/files/{quote(path, safe='')}/raw", params={"ref": ref})
            if current is None:
                actions.append({"action": "create", "file_path": path, "content": content})
            elif current != content:
                actions.append({"action": "update", "file_path": path, "content": content})
        if actions:
            await self._req("POST", "/repository/commits", json={
                "branch": branch, **({} if on_branch else {"start_branch": main}), "commit_message": title,
                "actions": actions, "author_name": author})
        elif not on_branch or await self.changed_file_count(branch) == 0:
            return None  # main already has them
        return await self.create_mr(branch, title, description, author, "")

    async def get_mr(self, iid: int) -> MergeRequest:
        m = await self._req("GET", f"/merge_requests/{iid}")
        if not m:
            raise CodeHostError(f"MR !{iid} does not exist")
        return await self._to_mr(m, detail=True)

    async def list_mrs(self, state: str = "opened") -> list[MergeRequest]:
        ms = await self._req("GET", "/merge_requests", params={"state": state, "per_page": 20}) or []
        return list(await asyncio.gather(*(self._to_mr(m, detail=False) for m in ms)))

    async def _diff_files(self, iid: int, per_page: int) -> list[dict[str, Any]]:
        """The merge request's changed files with their diffs. GitLab 17.5 answers 500 to /diffs with per_page
        (NoMethodError in its paginated diff collection): then the older /changes, which lists them all."""
        try:
            files = await self._req("GET", f"/merge_requests/{iid}/diffs", params={"per_page": per_page})
        except CodeHostError as exc:
            if "→ 500" not in str(exc):
                raise
            changes = await self._req("GET", f"/merge_requests/{iid}/changes")
            files = None if changes is None else changes.get("changes", [])
        if files is None:
            raise CodeHostError(f"MR !{iid} does not exist")
        return files

    async def diff(self, iid: int) -> str:
        files = await self._diff_files(iid, 50)
        parts = [f"--- {f['old_path']}\n+++ {f['new_path']}\n{f['diff']}" for f in files]
        text = "\n".join(parts)
        if len(text) > DIFF_LIMIT:  # said, so the model reads the rest of a file instead of asking for the diff again
            return (text[:DIFF_LIMIT] + f"\n[diff cut at {DIFF_LIMIT} characters; changed files: "
                    + ", ".join(f["new_path"] for f in files) + ". Read the rest with repo_read_file.]")
        return text or (f"(no changes: this merge request changes no file against {self.default_branch}, so there "
                        "is nothing to review or merge. Its work is not on its branch: request changes and say so.)")

    async def changed_files(self, iid: int) -> list[str]:
        files = await self._diff_files(iid, 100)
        return sorted({p for f in files for p in (f.get("old_path"), f.get("new_path")) if p})

    async def read_file(self, path: str, ref: str, limit: int = 14000) -> str:
        out = await self._req("GET", f"/repository/files/{quote(path.lstrip('/'), safe='')}/raw",
                              params={"ref": ref or self.default_branch})
        if out is None:
            raise CodeHostError(f"{path} not found at {ref or self.default_branch}")
        text = out if isinstance(out, str) else json.dumps(out)
        return text if len(text) <= limit else text[:limit] + f"\n[file cut at {limit} of {len(text)} characters]"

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


def code_host_for(project: dict[str, Any]) -> RestGitLab:
    mode = project.get("git_mode") or "none"
    if mode == "gitlab":
        return RestGitLab(project)
    if mode == "none":  # a project made without a repository (product verification)
        raise CodeHostError("This project has no repository")
    raise CodeHostError(f"Version control '{mode}' is no longer supported: the repository must be in GitLab")


# ------------------------------------------------------------------ connecting server workspaces to the repository

SANDBOX_STARTS = 3  # sandboxes started at once (each clones and provisions; more at once only queues)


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


async def start_workspaces(project_id: str) -> list[str]:
    """Every sandbox of a project created, provisioned and (when the project has a repository) cloned."""
    with get_conn() as conn:
        project = dict(conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone())
        servers = [dict(r) for r in conn.execute("SELECT * FROM servers WHERE project_id = ?", (project_id,))]
    if project.get("git_mode") == "none":
        return await setup_sandboxes(servers)
    return await setup_workspaces(project, servers)


async def setup_workspaces(project: dict[str, Any], servers: list[dict[str, Any]]) -> list[str]:
    """Check the GitLab project, then let every sandbox clone it for itself (with the bot token)."""
    await code_host_for(project).ensure()
    return await setup_sandboxes(servers)
