"""A project's deploy environments: rows people add and remove, each one an overlay in the GitOps repository.

Adding an environment writes overlays/<name>/kustomization.yaml (starting at the version of the environment it is
released from) and pushes it; the ArgoCD ApplicationSet creates the app for every overlay, so the environment comes
up within seconds. Removing one deletes its overlay, and ArgoCD deletes the app and what it deployed. With Docker as
the CD tool (services/docker_cd.py) the platform does ArgoCD's part: one container per overlay.

How versions move is data too: an environment is either deployed by CI after every merge (auto_deploy) or released
from another one (promote_from), and a protected one needs an approval by a person with one of its approver roles
for the exact version, used once.
"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from app.db import get_conn, new_id, now_iso

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,18}[a-z0-9]$")
MANAGER_ROLES = {"TECH_LEAD", "DEVOPS"}  # people who may add, change and remove environments (and maintainers)
APPROVAL_HOURS = 2
GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "HOME": "/tmp", "PATH": "/usr/bin:/bin:/usr/local/bin"}


class EnvError(ValueError):
    """A request the environments cannot take; the message says why, for a person."""


# ------------------------------------------------------------------------------------------------ rows

def _row(r: Any) -> dict[str, Any]:
    d = dict(r)
    d["auto_deploy"] = bool(d["auto_deploy"])
    d["qa"] = bool(d["qa"])
    d["protected"] = bool(d["protected"])
    d["approver_roles"] = json.loads(d.pop("approver_roles_json") or "[]")
    d.pop("project_id", None)
    return d


def list_envs(project_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM environments WHERE project_id = ? ORDER BY position, name",
                            (project_id,)).fetchall()
    return [_row(r) for r in rows]


def get_env(project_id: str, name: str) -> dict[str, Any] | None:
    return next((e for e in list_envs(project_id) if e["name"] == name), None)


def validate(envs: list[dict[str, Any]]) -> None:
    """The whole set must make a pipeline: unique names, every release source exists, no cycles, at least one
    environment that CI deploys."""
    names = [e["name"] for e in envs]
    if len(set(names)) != len(names):
        raise EnvError("Environment names must be unique.")
    by = {e["name"]: e for e in envs}
    for e in envs:
        if not NAME_RE.match(e["name"]):
            raise EnvError(f"'{e['name']}': use 3-20 lowercase letters, digits or '-', starting with a letter.")
        if e["auto_deploy"] and e["promote_from"]:
            raise EnvError(f"{e['name']}: an environment is either deployed by CI or released from another one, not both.")
        if not e["auto_deploy"]:
            if not e["promote_from"]:
                raise EnvError(f"{e['name']}: say which environment its versions come from.")
            if e["promote_from"] not in by:
                raise EnvError(f"{e['name']}: there is no environment '{e['promote_from']}' to release from.")
        if e["protected"] and not e["approver_roles"]:
            raise EnvError(f"{e['name']}: a protected environment needs at least one approver role.")
        seen, cur = {e["name"]}, e
        while cur["promote_from"]:
            cur = by[cur["promote_from"]]
            if cur["name"] in seen:
                raise EnvError(f"{e['name']}: releases would go round in a circle.")
            seen.add(cur["name"])
    if envs and not any(e["auto_deploy"] for e in envs):
        raise EnvError("At least one environment must be deployed by CI after each merge.")


def may_manage(member: dict[str, Any]) -> bool:
    return member.get("role") in MANAGER_ROLES or bool(member.get("is_maintainer"))


# ------------------------------------------------------------------------------------------------ GitOps repository

NO_VERSION_YET = "0000000"


def _is_url(raw: str) -> bool:
    return raw.startswith(("http://", "https://"))


def _token(cfg: dict[str, Any]) -> str:
    """A remote GitOps repository is reached with the project's code host token (it is on the same GitLab)."""
    with get_conn() as conn:
        row = conn.execute("SELECT git_token FROM projects WHERE id = ?", (cfg.get("project_id", ""),)).fetchone()
    return (row[0] if row else "") or ""


def _source(cfg: dict[str, Any]) -> tuple[str, str]:
    """(what git clones and pushes to, a secret to keep out of messages). Raises EnvError when there is none.
    An http(s) repository is on the code host and is reached with the project's token; any other git URL is used as
    it is (tests use a bare repository's path)."""
    raw = (cfg.get("gitops_repo") or "").strip()
    if not raw:
        raise EnvError("This project has no GitOps repository.")
    if not _is_url(raw):
        return raw, ""
    token = _token(cfg)
    if not token:
        raise EnvError("The GitOps repository is on the code host, but this project has no code host token.")
    scheme, rest = raw.split("://", 1)
    return f"{scheme}://oauth2:{token}@{rest}", token


def _git(*args: str, cwd: Path | None = None, secret: str = "") -> str:
    res = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=30, env=GIT_ENV)
    if res.returncode != 0:
        text = (res.stderr or res.stdout).strip()[:300]
        raise EnvError(f"git {args[0]} failed: {text.replace(secret, '***') if secret else text}")
    return res.stdout


# The repository is read through a shallow clone, kept a few seconds: the deploy status reads every
# environment's version at once, and commits made here drop it.
_SNAPSHOT_SECONDS = 10.0
_snapshots: dict[str, tuple[float, dict[str, str]]] = {}


def _overlays(cfg: dict[str, Any], strict: bool = False) -> dict[str, str]:
    """Environment name -> its kustomization.yaml, as on the main branch of the GitOps repository. A repository that
    cannot be read gives {} (no versions to show), or with strict raises EnvError: the Docker deployer must not take
    "unreadable" for "no environments left" and remove them."""
    raw = cfg.get("gitops_repo") or ""
    if not raw:
        if strict:
            raise EnvError("This project has no GitOps repository.")
        return {}
    cached = _snapshots.get(raw)
    if cached and time.monotonic() - cached[0] < _SNAPSHOT_SECONDS:
        return cached[1]
    try:
        src, secret = _source(cfg)
        with tempfile.TemporaryDirectory(prefix="gitops-") as tmp:
            _git("clone", "-q", "--depth", "1", "--branch", "main", src, tmp + "/w", secret=secret)
            texts = {d.name: (d / "kustomization.yaml").read_text() for d in sorted(Path(tmp, "w", "overlays").glob("*"))
                     if (d / "kustomization.yaml").is_file()}
    except EnvError:
        if strict:
            raise
        return {}
    _snapshots[raw] = (time.monotonic(), texts)
    return texts


def read_tag(cfg: dict[str, Any], env: str) -> str:
    """The version (image tag) the GitOps repository asks for in one environment; '' if it has no overlay."""
    m = re.search(r'^\s*newTag:\s*"?([0-9a-f]+)"?\s*$', _overlays(cfg).get(env, ""), re.M)
    return m.group(1) if m and m.group(1) != NO_VERSION_YET else ""  # waiting for its first build: no version


def overlay_names(cfg: dict[str, Any]) -> list[str]:
    return list(_overlays(cfg))


def overlay_yaml(cfg: dict[str, Any], env: dict[str, Any], tag: str) -> str:
    # with Docker the image is on this machine, under its own name: no registry
    needed = ("image", "app_name") if cfg.get("cd") == "docker" else ("image", "image_registry", "app_name")
    missing = [k for k in needed if not cfg.get(k)]
    if missing:  # set with the project (CD tool + Pipeline step); nothing is guessed
        raise EnvError(f"The project's deploy settings lack {', '.join(missing)}: give it the generated pipeline "
                       "(Pipeline step, or POST /api/projects/<id>/pipeline)")
    image, registry, app = cfg["image"], cfg.get("image_registry") or "", cfg["app_name"]
    return (
        "apiVersion: kustomize.config.k8s.io/v1beta1\n"
        "kind: Kustomization\n"
        f"namespace: {cfg.get('namespace_prefix', '')}{env['name']}\n"
        "resources: [../../base]\n"
        "replicas:\n"
        f"  - name: {app}\n"
        f"    count: {int(env['replicas'])}\n"
        "patches:\n"
        f"  - target: {{kind: Service, name: {app}}}\n"
        "    patch: |-\n"
        "      - op: replace\n"
        "        path: /spec/ports/0/nodePort\n"
        f"        value: {int(env['node_port'])}\n"
        "# Managed by the platform (Deployments → Environments). Jenkins changes the two version lines below: CI for\n"
        "# environments deployed after each merge, the release job for the others.\n"
        "images:\n"
        f"  - name: {image}\n"
        f"    newName: {registry + '/' if registry else ''}{image}\n"
        f'    newTag: "{tag}"\n'
        "configMapGenerator:\n"
        "  - name: app-config\n"
        "    literals:\n"
        f"      - APP_ENV={env['name']}\n"
        f"      - APP_VERSION={tag}\n"
    )


def set_versions(cfg: dict[str, Any], names: list[str], tag: str, message: str) -> str:
    """Point overlays/<name> of each environment at version <tag> (the two version lines, as the Jenkinsfiles do) and
    push. The platform's own CI and releases (services/builder.py). Raises EnvError for an environment with no
    overlay."""
    def to(name: str) -> Callable[[str | None], str]:
        def change(text: str | None) -> str:
            if text is None:
                raise EnvError(f"no environment {name} (overlays/{name} is missing)")
            text = re.sub(r'^( *newTag: ).*$', rf'\g<1>"{tag}"', text, flags=re.M)
            return re.sub(r'^( *- APP_VERSION=).*$', rf'\g<1>{tag}', text, flags=re.M)
        return change

    return _commit_overlays(cfg, {n: to(n) for n in names}, message, "jarvis-ci")


def _commit_overlays(cfg: dict[str, Any], changes: dict[str, Any], message: str, author: str,
                     if_missing: dict[str, str] | None = None) -> str:
    """Write (or with None, delete) overlays/<name>/kustomization.yaml and push; retried when Jenkins pushed first.
    A change may also be a function of the file as it is on the tip (None when it is missing) giving the new text.
    if_missing: other files (by path) written only where the repository has none yet (a new project's base/)."""
    src, secret = _source(cfg)
    _snapshots.pop(cfg.get("gitops_repo") or "", None)
    for _ in range(3):
        with tempfile.TemporaryDirectory(prefix="gitops-") as tmp:
            work = Path(tmp) / "w"
            _git("clone", "-q", src, str(work), secret=secret)
            for name, content in changes.items():
                d = work / "overlays" / name
                if callable(content):
                    f = d / "kustomization.yaml"
                    content = content(f.read_text() if f.is_file() else None)
                if content is None:
                    if d.is_dir():
                        _git("rm", "-r", "-q", f"overlays/{name}", cwd=work)
                else:
                    d.mkdir(parents=True, exist_ok=True)
                    (d / "kustomization.yaml").write_text(content)
                    _git("add", f"overlays/{name}/kustomization.yaml", cwd=work)
            for path, content in (if_missing or {}).items():
                f = work / path
                if not f.exists():
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_text(content)
                    _git("add", path, cwd=work)
            if not _git("status", "--porcelain", cwd=work).strip():
                return _git("rev-parse", "--short", "HEAD", cwd=work).strip()
            _git("-c", f"user.name={author}", "-c", "user.email=platform@jarvis.local", "commit", "-q", "-m", message,
                 cwd=work)
            try:
                _git("push", "-q", "origin", "HEAD:main", cwd=work, secret=secret)
            except EnvError as exc:
                if "rejected" in str(exc) or "fetch first" in str(exc) or "non-fast-forward" in str(exc):
                    continue  # someone pushed in between: start again from the new tip
                raise
            _snapshots.pop(cfg.get("gitops_repo") or "", None)
            if cfg.get("cd") == "docker":
                from app.services import docker_cd

                docker_cd.kick()  # bring the containers in line now, not at the next look
            return _git("rev-parse", "--short", "HEAD", cwd=work).strip()
    raise EnvError("The GitOps repository kept changing; try again.")


# ------------------------------------------------------------------------------------------------ changes by people

def _free_port(cfg: dict[str, Any], envs: list[dict[str, Any]]) -> int:
    lo, hi = (cfg.get("node_ports") or [30081, 30099])[:2]
    used = {e["node_port"] for e in envs}
    port = next((p for p in range(int(lo), int(hi) + 1) if p not in used), None)
    if port is None:
        raise EnvError(f"No free NodePort left in {lo}-{hi}.")
    return port


def _normalise(body: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    e = dict(base or {"replicas": 1, "promote_from": "", "auto_deploy": False, "qa": False, "protected": False,
                      "approver_roles": []})
    for k in ("name", "replicas", "promote_from", "auto_deploy", "qa", "protected", "approver_roles"):
        if k in body and body[k] is not None:
            e[k] = body[k]
    e["name"] = str(e.get("name", "")).strip().lower()
    e["promote_from"] = "" if e["auto_deploy"] else str(e["promote_from"] or "").strip().lower()
    e["approver_roles"] = sorted({str(r).upper() for r in e["approver_roles"] or []}) if e["protected"] else []
    e["replicas"] = int(e["replicas"])
    if not 1 <= e["replicas"] <= 5:
        raise EnvError("Replicas must be between 1 and 5.")
    return e


def _save(project_id: str, envs: list[dict[str, Any]]) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM environments WHERE project_id = ?", (project_id,))
        for i, e in enumerate(envs):
            conn.execute(
                "INSERT INTO environments (project_id, name, position, url, node_port, replicas, promote_from, "
                "auto_deploy, qa, protected, approver_roles_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (project_id, e["name"], i, e["url"], e["node_port"], e["replicas"], e["promote_from"],
                 int(e["auto_deploy"]), int(e["qa"]), int(e["protected"]), json.dumps(e["approver_roles"]),
                 e.get("created_at") or now_iso()))


def _ordered(envs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pipeline order: CI-deployed environments first, then each one after the environment it is released from."""
    by = {e["name"]: e for e in envs}

    def depth(e: dict[str, Any]) -> int:
        n = 0
        while e["promote_from"] and e["promote_from"] in by and n < len(envs):
            e, n = by[e["promote_from"]], n + 1
        return n

    return sorted(envs, key=lambda e: (depth(e), e.get("position", 0)))


def _single_qa(envs: list[dict[str, Any]], qa_name: str) -> None:
    for e in envs:
        e["qa"] = e["name"] == qa_name


def plan_initial(cfg: dict[str, Any], bodies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A new project's whole pipeline, as given on the creation form: checked, with ports and URLs, in order."""
    envs: list[dict[str, Any]] = []
    for b in bodies:
        e = _normalise(b)
        e["node_port"] = _free_port(cfg, envs)
        e["url"] = (cfg.get("env_url_template") or "").format(node_port=e["node_port"])
        e["position"] = len(envs)
        envs.append(e)
    if sum(e["qa"] for e in envs) > 1:
        raise EnvError("Only one environment is where QA happens.")
    if envs:
        validate(envs)
    return _ordered(envs)


def write_initial(project_id: str, cfg: dict[str, Any], envs: list[dict[str, Any]], author: str,
                  base: dict[str, str] | None = None) -> str:
    """Commit every overlay of a new project at once and save the rows. All of them wait for the first CI build
    (version NO_VERSION_YET); after it, CI deploys its environments and releases move the others."""
    if not envs:
        return ""
    if list_envs(project_id):
        raise EnvError("This project already has environments; add more in Deployments.")
    taken = set(overlay_names(cfg)) & {e["name"] for e in envs}
    if taken:
        raise EnvError(f"The GitOps repository already has overlays/{', overlays/'.join(sorted(taken))}.")
    sha = _commit_overlays(cfg, {e["name"]: overlay_yaml(cfg, e, NO_VERSION_YET) for e in envs},
                           f"env: add {', '.join(e['name'] for e in envs)} (new project, by {author})", author,
                           if_missing=base)
    _save(project_id, envs)
    return sha


def add_env(project: dict[str, Any], cfg: dict[str, Any], body: dict[str, Any], by: dict[str, Any]) -> dict[str, Any]:
    envs = list_envs(project["id"])
    e = _normalise(body)
    if cfg.get("cd") == "docker":
        e["replicas"] = 1  # one container per environment
    e["node_port"] = _free_port(cfg, envs)
    e["url"] = cfg.get("env_url_template", "").format(node_port=e["node_port"])
    e["position"] = len(envs)
    new = [*envs, e]
    if e["qa"]:
        _single_qa(new, e["name"])
    validate(new)
    if e["name"] in overlay_names(cfg):
        raise EnvError(f"overlays/{e['name']} already exists in the GitOps repository; pick another name.")
    source = e["promote_from"] or next((x["name"] for x in envs if x["auto_deploy"]), "")
    tag = read_tag(cfg, source) if source else ""
    if not tag and e["auto_deploy"] and not envs:
        # A new project's first environment: nothing is built yet. It waits for the first CI build, which sets
        # its version (until then its pod cannot pull an image).
        tag = NO_VERSION_YET
    if not tag:
        raise EnvError("No version to start from: deploy something first.")
    sha = _commit_overlays(cfg, {e["name"]: overlay_yaml(cfg, e, tag)},
                           f"env: add {e['name']} at {tag} (by {by['name']})", by["name"])
    _save(project["id"], _ordered(new))
    return {"environment": get_env(project["id"], e["name"]), "gitops_commit": sha, "version": tag}


def update_env(project: dict[str, Any], cfg: dict[str, Any], name: str, body: dict[str, Any],
               by: dict[str, Any]) -> dict[str, Any]:
    envs = list_envs(project["id"])
    cur = next((e for e in envs if e["name"] == name), None)
    if not cur:
        raise EnvError(f"No environment '{name}'.")
    body = {k: v for k, v in body.items() if k != "name"}
    e = _normalise(body, cur)
    if cfg.get("cd") == "docker":
        e["replicas"] = 1  # one container per environment
    new = [e if x["name"] == name else x for x in envs]
    if e["qa"]:
        _single_qa(new, name)
    validate(new)
    sha = ""
    if e["replicas"] != cur["replicas"]:
        tag = read_tag(cfg, name)
        if not tag:
            raise EnvError(f"overlays/{name} is missing from the GitOps repository.")
        sha = _commit_overlays(cfg, {name: overlay_yaml(cfg, e, tag)},
                               f"env: {name} replicas {cur['replicas']} -> {e['replicas']} (by {by['name']})", by["name"])
    _save(project["id"], _ordered(new))
    return {"environment": get_env(project["id"], name), "gitops_commit": sha}


def remove_env(project: dict[str, Any], cfg: dict[str, Any], name: str, by: dict[str, Any]) -> dict[str, Any]:
    envs = list_envs(project["id"])
    cur = next((e for e in envs if e["name"] == name), None)
    if not cur:
        raise EnvError(f"No environment '{name}'.")
    if cur["protected"] and by.get("role") not in cur["approver_roles"]:
        raise EnvError(f"{name} is protected: only {' or '.join(cur['approver_roles'])} may remove it.")
    users = [e["name"] for e in envs if e["promote_from"] == name]
    if users:
        raise EnvError(f"{', '.join(users)} release from {name}; change that first.")
    rest = [e for e in envs if e["name"] != name]
    validate(rest)
    sha = _commit_overlays(cfg, {name: None}, f"env: remove {name} (by {by['name']})", by["name"])
    _save(project["id"], rest)
    with get_conn() as conn:
        conn.execute("DELETE FROM release_approvals WHERE project_id = ? AND env = ?", (project["id"], name))
    return {"removed": name, "gitops_commit": sha}


# ------------------------------------------------------------------------------------------------ approvals

def _now() -> datetime:
    return datetime.now(timezone.utc)


def active_approval(project_id: str, env: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM release_approvals WHERE project_id = ? AND env = ? AND used_at = '' AND expires_at > ? "
            "ORDER BY created_at DESC LIMIT 1", (project_id, env, _now().isoformat())).fetchone()
    return dict(row) if row else None


def approve(project: dict[str, Any], cfg: dict[str, Any], name: str, by: dict[str, Any]) -> dict[str, Any]:
    env = get_env(project["id"], name)
    if not env:
        raise EnvError(f"No environment '{name}'.")
    if not env["protected"]:
        raise EnvError(f"{name} is not protected; releases to it need no approval.")
    if by.get("role") not in env["approver_roles"]:
        raise EnvError(f"Only {' or '.join(env['approver_roles'])} may approve releases to {name}.")
    version = read_tag(cfg, env["promote_from"])
    if not version:
        raise EnvError(f"{env['promote_from']} has no version to release.")
    if version == read_tag(cfg, name):
        raise EnvError(f"{name} already runs {version}.")
    expires = _now() + timedelta(hours=APPROVAL_HOURS)
    with get_conn() as conn:
        conn.execute("DELETE FROM release_approvals WHERE project_id = ? AND env = ? AND used_at = ''",
                     (project["id"], name))
        conn.execute(
            "INSERT INTO release_approvals (id, project_id, env, version, member_id, member_name, created_at, "
            "expires_at) VALUES (?,?,?,?,?,?,?,?)",
            (new_id("rel"), project["id"], name, version, by["id"], by["name"], now_iso(), expires.isoformat()))
    return active_approval(project["id"], name) or {}


def revoke(project_id: str, name: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM release_approvals WHERE project_id = ? AND env = ? AND used_at = ''",
                     (project_id, name))


def use_approval(approval_id: str) -> None:
    with get_conn() as conn:
        conn.execute("UPDATE release_approvals SET used_at = ? WHERE id = ?", (now_iso(), approval_id))
