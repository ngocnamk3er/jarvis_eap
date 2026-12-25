"""ArgoCD for a project with CD: the platform registers the GitOps repository and creates the project's
ApplicationSet through ArgoCD's API, so nobody has to run kubectl before a project is made.

The ApplicationSet turns every overlays/<env> directory on the GitOps repository's main branch into Application
<namespace_prefix><env> in namespace <namespace_prefix><env> (created by ArgoCD), synced automatically and pruned
when the overlay goes away. The repository is registered with the project's GitLab token (read access is enough).

The API token is an ArgoCD account's (one per machine): it may create and update applicationsets in project
"default" and repositories. infra/deploy/README.md shows how to make that account.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from app.config import settings

APP_PROJECT = "default"
NAMESPACE = "argocd"


class ArgoError(Exception):
    pass


async def _call(method: str, url: str, auth: str, path: str, **kw: Any) -> httpx.Response:
    try:
        # ArgoCD usually serves a self-signed certificate: verified only when ARGOCD_VERIFY_TLS is on
        async with httpx.AsyncClient(timeout=15, verify=settings.argocd_verify_tls) as client:
            return await client.request(method, f"{url.rstrip('/')}{path}",
                                        headers={"Authorization": auth, "Content-Type": "application/json"}, **kw)
    except httpx.HTTPError as exc:
        raise ArgoError(f"ArgoCD unreachable: {exc}") from exc


def _fail(r: httpx.Response, what: str) -> ArgoError:
    try:
        msg = r.json().get("message") or r.text
    except ValueError:
        msg = r.text
    return ArgoError(f"ArgoCD did not {what} (HTTP {r.status_code}): {msg[:200]}")


async def whoami(url: str, auth: str) -> str:
    r = await _call("GET", url, auth, "/api/v1/session/userinfo")
    if r.status_code != 200:
        raise _fail(r, "answer")
    me = r.json()
    if not me.get("loggedIn"):
        raise ArgoError("ArgoCD did not accept the API token")
    return me.get("username") or "?"


async def can(url: str, auth: str, resource: str, action: str, obj: str) -> bool:
    r = await _call("GET", url, auth, f"/api/v1/account/can-i/{resource}/{action}/{quote(obj, safe='')}")
    return r.status_code == 200 and r.json().get("value") == "yes"


async def check(url: str, auth: str, appset_name: str) -> str:
    """Sign in and make sure the token may do what the setup step does. Returns a line for the form."""
    who = await whoami(url, auth)
    missing = [what for what, ok in (
        ("create applicationsets", await can(url, auth, "applicationsets", "create", f"{APP_PROJECT}/{appset_name}")),
        ("create repositories", await can(url, auth, "repositories", "create", "*")),
    ) if not ok]
    if missing:
        raise ArgoError(f"signed in as {who}, but it may not {' or '.join(missing)}")
    return f"signed in as {who}"


def repo_url(cfg: dict[str, Any], git_base_url: str) -> str:
    """The GitOps repository as ArgoCD reaches it: the GitLab part swapped for argocd_gitlab_url when given (ArgoCD
    in a cluster does not reach the GitLab at localhost)."""
    repo = cfg["gitops_repo"].rstrip("/")
    seen = (cfg.get("argocd_gitlab_url") or "").rstrip("/")
    base = git_base_url.rstrip("/")
    if seen and base and repo.startswith(base + "/"):
        return seen + repo[len(base):]
    return repo


def appset_name(cfg: dict[str, Any], key: str) -> str:
    return cfg.get("appset") or key.lower()


def appset(name: str, repo: str, prefix: str) -> dict[str, Any]:
    """The project's ApplicationSet: one Application per overlays/<env> directory."""
    path = "{{.path.basename}}"
    return {
        "metadata": {"name": name, "namespace": NAMESPACE, "labels": {"app.kubernetes.io/managed-by": "jarvis"}},
        "spec": {
            "goTemplate": True,
            "goTemplateOptions": ["missingkey=error"],
            "generators": [{"git": {"repoURL": repo, "revision": "main", "directories": [{"path": "overlays/*"}],
                                    "requeueAfterSeconds": 15}}],
            "template": {
                "metadata": {"name": f"{prefix}{path}", "finalizers": ["resources-finalizer.argocd.argoproj.io"]},
                "spec": {
                    "project": APP_PROJECT,
                    "source": {"repoURL": repo, "targetRevision": "main", "path": "{{.path.path}}"},
                    "destination": {"server": "https://kubernetes.default.svc", "namespace": f"{prefix}{path}"},
                    "syncPolicy": {"automated": {"prune": True, "selfHeal": True},
                                   "syncOptions": ["CreateNamespace=true"]},
                },
            },
        },
    }


async def put_repository(url: str, auth: str, repo: str, token: str) -> None:
    body = {"type": "git", "repo": repo, "username": "oauth2", "password": token}
    r = await _call("POST", url, auth, "/api/v1/repositories?upsert=true", json=body)
    if r.status_code != 200:
        raise _fail(r, f"register {repo}")


async def put_appset(url: str, auth: str, spec: dict[str, Any]) -> str:
    """Create or update the ApplicationSet. Returns 'created' or 'updated'."""
    name = spec["metadata"]["name"]
    there = (await _call("GET", url, auth, f"/api/v1/applicationsets/{quote(name)}")).status_code == 200
    r = await _call("POST", url, auth, "/api/v1/applicationsets?upsert=true", json=spec)
    if r.status_code != 200:
        raise _fail(r, f"take ApplicationSet {name}")
    return "updated" if there else "created"
