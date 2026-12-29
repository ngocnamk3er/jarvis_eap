"""New repositories for a project, made by the platform on GitLab ("GitLab: create new repositories" on the form).

With a setup token (Owner or Maintainer of the parent group, or an admin's), used once and never stored:
- group <parent>/<key> (or top-level group <key> without a parent), private;
- project <key> (code) with the starter app on main, and project <key>-deploy (GitOps) with a README on main;
- main protected: code takes no pushes and merges by Maintainers (people merge, agents do not); GitOps main takes
  pushes from Developers (the platform writes overlays, Jenkins changes versions);
- a group access token with role Developer (api, write_repository) for that group only: the token the project keeps,
  as with repositories made by hand.

Running it again reuses what is there (a main branch that exists is left as it is) and makes a new token.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any
from urllib.parse import quote

import httpx

GROUP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*$")
LEVELS = {10: "Guest", 20: "Reporter", 30: "Developer", 40: "Maintainer", 50: "Owner"}


class RepoSetupError(Exception):
    pass


def paths(base_url: str, parent: str, key: str) -> dict[str, str]:
    """Where the project's repositories go."""
    k = key.lower()
    parent = parent.strip().strip("/")
    group = f"{parent}/{k}" if parent else k
    return {"parent": parent, "group": group, "code": f"{group}/{k}", "deploy": f"{group}/{k}-deploy",
            "gitops_repo": f"{base_url.rstrip('/')}/{group}/{k}-deploy.git"}


def check_parent(parent: str) -> None:
    if parent and not GROUP_RE.match(parent.strip().strip("/")):
        raise RepoSetupError(f"'{parent}' is not a GitLab group path")


class _GitLab:
    def __init__(self, base_url: str, token: str):
        self.api = base_url.rstrip("/") + "/api/v4"
        self.token = token

    async def req(self, method: str, path: str, **kw: Any) -> Any:
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                r = await client.request(method, self.api + path, headers={"PRIVATE-TOKEN": self.token}, **kw)
        except httpx.HTTPError as exc:
            raise RepoSetupError(f"GitLab unreachable: {exc}") from exc
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            try:
                body = r.json()
                msg = body.get("message") or body.get("error") or r.text
            except ValueError:
                msg = r.text
            raise RepoSetupError(f"GitLab {method} {path} → {r.status_code}: {str(msg)[:300]}")
        return r.json() if r.content else {}

    async def group(self, path: str) -> dict[str, Any] | None:
        return await self.req("GET", f"/groups/{quote(path, safe='')}")

    async def project(self, path: str) -> dict[str, Any] | None:
        return await self.req("GET", f"/projects/{quote(path, safe='')}")


async def check(base_url: str, token: str, parent: str, key: str) -> str:
    """Can this token make the project's repositories? Returns a line for the form. Raises RepoSetupError."""
    check_parent(parent)
    gl = _GitLab(base_url, token)
    me = await gl.req("GET", "/user")
    if not me:
        raise RepoSetupError("GitLab did not accept the setup token")
    p = paths(base_url, parent, key)
    if p["parent"]:
        grp = await gl.group(p["parent"])
        if not grp:
            raise RepoSetupError(f"group {p['parent']} not found or not visible to {me['username']}")
        member = await gl.req("GET", f"/groups/{grp['id']}/members/all/{me['id']}")
        level = (member or {}).get("access_level", 0)
        if level < 40 and not me.get("is_admin"):
            raise RepoSetupError(f"{me['username']} is {LEVELS.get(level, 'not a member')} of {p['parent']}: "
                                 "making a subgroup needs Maintainer or Owner")
        who = f"{me['username']} ({'admin' if me.get('is_admin') else LEVELS[level]}) on {p['parent']}"
    else:
        if not me.get("can_create_group") and not me.get("is_admin"):
            raise RepoSetupError(f"{me['username']} may not make top-level groups: give a parent group")
        who = f"{me['username']} (may make top-level groups)"
    there = await gl.group(p["group"])
    return f"{who}; {'reuses' if there else 'makes'} group {p['group']} with {p['code']} and {p['deploy']}"


async def _protect(gl: _GitLab, project_id: int, branch: str, push: int, merge: int) -> None:
    await gl.req("DELETE", f"/projects/{project_id}/protected_branches/{quote(branch, safe='')}")
    await gl.req("POST", f"/projects/{project_id}/protected_branches",
                 json={"name": branch, "push_access_level": push, "merge_access_level": merge})


async def _seed(gl: _GitLab, project: dict[str, Any], branch: str, files: dict[str, str], message: str) -> bool:
    """The first commit of an empty repository. False when the branch is there already."""
    if await gl.req("GET", f"/projects/{project['id']}/repository/branches/{quote(branch, safe='')}"):
        return False
    actions = [{"action": "create", "file_path": f, "content": c} for f, c in files.items()]
    await gl.req("POST", f"/projects/{project['id']}/repository/commits",
                 json={"branch": branch, "commit_message": message, "actions": actions,
                       "author_name": "Jarvis platform", "author_email": "jarvis@platform.local"})
    return True


async def provision(base_url: str, token: str, parent: str, key: str, name: str, branch: str,
                    code_files: dict[str, str], gitops_files: dict[str, str]) -> dict[str, str]:
    """Make (or reuse) the group, both repositories and their first commits, protect main and make the project's
    Developer token. Returns {"token", "detail"}. Raises RepoSetupError."""
    check_parent(parent)
    gl = _GitLab(base_url, token)
    p = paths(base_url, parent, key)
    k = key.lower()
    done: list[str] = []

    group = await gl.group(p["group"])
    if not group:
        body: dict[str, Any] = {"name": key, "path": k, "visibility": "private"}
        if p["parent"]:
            parent_group = await gl.group(p["parent"])
            if not parent_group:
                raise RepoSetupError(f"group {p['parent']} not found")
            body["parent_id"] = parent_group["id"]
        group = await gl.req("POST", "/groups", json=body)
        done.append(f"group {p['group']}")

    projects = {}
    for role, path, repo_name in (("code", p["code"], k), ("deploy", p["deploy"], f"{k}-deploy")):
        proj = await gl.project(path)
        if not proj:
            proj = await gl.req("POST", "/projects", json={
                "name": repo_name, "path": repo_name, "namespace_id": group["id"], "visibility": "private",
                "initialize_with_readme": False, "default_branch": branch,
                # no .gitlab-ci.yml: with Auto DevOps on, GitLab would make jobs that no runner may ever run
                "auto_devops_enabled": False})
            done.append(path)
        projects[role] = proj

    if await _seed(gl, projects["code"], branch, code_files, "Starter app"):
        done.append("starter app")
    await _seed(gl, projects["deploy"], branch, gitops_files, "GitOps repository")
    await _protect(gl, projects["code"]["id"], branch, 0, 40)  # people merge; nobody pushes
    await _protect(gl, projects["deploy"]["id"], branch, 30, 30)  # the platform and Jenkins push
    expires = (dt.date.today() + dt.timedelta(days=364)).isoformat()
    tok = await gl.req("POST", f"/groups/{group['id']}/access_tokens", json={
        "name": f"jarvis-{k}", "access_level": 30, "scopes": ["api", "write_repository"], "expires_at": expires})
    if not tok or not tok.get("token"):
        raise RepoSetupError("GitLab did not make the group access token")
    detail = (f"made {', '.join(done)}; " if done else "reused what was there; ") + \
             f"main protected; Developer token jarvis-{k} (until {expires})"
    return {"token": tok["token"], "detail": detail}
