"""Workspace sandboxes: a member's server is a kubernetes-sigs/agent-sandbox `Sandbox`.

One Sandbox per server row with exec_mode "sandbox" (a member's personal workspace): its own pod, a persistent volume
at /workspace, a Service the sandbox-router reaches it by. The pod runs with the cluster's default runtime (runc; Kata
VMs until 2026-12-28), so it shares the node's kernel: it runs as uid 1000 with no capabilities, no privilege
escalation, the default seccomp profile and no Kubernetes API token. A sandbox made on Kata is moved off it the next
time it is started (its volume stays). The platform:
- creates it on first use and resumes it when it was suspended (spec.operatingMode);
- provisions it once: git identity, git credentials and a clone of the project's repository into the server's
  work_dir, straight from GitLab with the project's token (GitLab's protected main keeps agents off main). No
  repository (product verification): identity only, no clone;
- runs commands through the router's /execute (token required), each under `timeout`, from work_dir.

The upstream runtime splits the command with shlex and runs it without a shell, so every command goes to it as
`timeout ... bash -c '<command>'`.
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import shlex
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.config import settings
from app.db import get_conn

API = "agents.x-k8s.io/v1beta1"
READ_MARKER = "bash -c " + shlex.quote('cat "$HOME/.jarvis-provisioned" 2>/dev/null')
CHUNK = 48_000  # base64 characters per write: one argv string must stay under the kernel's 128 KiB

_ready: set[str] = set()  # sandboxes seen ready and provisioned by this process
_locks: dict[str, asyncio.Lock] = {}


class SandboxError(Exception):
    pass


def _router_token() -> str:
    if settings.sandbox_router_token:
        return settings.sandbox_router_token
    raise SandboxError("No sandbox router token: set SANDBOX_ROUTER_TOKEN in backend/.env (infra/sandbox/README.md)")


def sandbox_name(server: dict[str, Any]) -> str:
    """A DNS label from the server id: srv_u_nam -> ws-srv-u-nam."""
    return ("ws-" + re.sub(r"[^a-z0-9-]+", "-", server["id"].lower())).strip("-")[:60]


async def _kubectl(*args: str, stdin: str | None = None, timeout: int = 60) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "kubectl", "--context", settings.sandbox_kube_context, "-n", settings.sandbox_namespace, *args,
        stdin=asyncio.subprocess.PIPE if stdin is not None else None,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(stdin.encode() if stdin is not None else None), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return 124, f"kubectl {' '.join(args[:2])} timed out"
    return proc.returncode or 0, out.decode(errors="replace")


# The pod's own settings: no runtime class (the default runtime), locked down since it shares the node's kernel.
POD_SECURITY = {"runAsNonRoot": True, "runAsUser": 1000, "runAsGroup": 1000, "fsGroup": 1000,
                "seccompProfile": {"type": "RuntimeDefault"}}
CONTAINER_SECURITY = {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}


def manifest(name: str, server: dict[str, Any]) -> dict[str, Any]:
    return {
        "apiVersion": API,
        "kind": "Sandbox",
        "metadata": {"name": name, "namespace": settings.sandbox_namespace,
                     "labels": {"jarvis/server": server["id"], "jarvis/project": server["project_id"]}},
        "spec": {
            "service": True,
            "podTemplate": {"spec": {
                "automountServiceAccountToken": False,
                "securityContext": POD_SECURITY,
                "containers": [{
                    "name": "runtime",
                    "image": settings.sandbox_image,
                    "imagePullPolicy": "IfNotPresent",
                    "env": [{"name": "HOME", "value": "/workspace/.home"}],
                    "ports": [{"containerPort": 8888}],
                    "resources": {"limits": {"cpu": settings.sandbox_cpu, "memory": settings.sandbox_memory},
                                  "requests": {"cpu": "250m", "memory": "512Mi"}},
                    "volumeMounts": [{"name": "workspace", "mountPath": "/workspace"}],
                    "securityContext": CONTAINER_SECURITY,
                }],
            }},
            "volumeClaimTemplates": [{
                "metadata": {"name": "workspace"},
                "spec": {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": settings.sandbox_disk}}},
            }],
        },
    }


async def state(server: dict[str, Any]) -> str:
    """missing | starting | running | suspended"""
    code, out = await _kubectl("get", "sandbox", sandbox_name(server), "-o", "json")
    if code:
        return "missing" if "NotFound" in out else "unknown"
    obj = json.loads(out)
    if (obj.get("spec") or {}).get("operatingMode") == "Suspended":
        return "suspended"
    ready = any(c.get("type") == "Ready" and c.get("status") == "True"
                for c in (obj.get("status") or {}).get("conditions") or [])
    return "running" if ready else "starting"


async def _off_kata(name: str, st: str) -> str:
    """A sandbox made on Kata: its pod template loses the runtime class and gets the security settings above; a
    running one is stopped so that it starts again from the new template (the volume stays). Returns the new state."""
    code, out = await _kubectl("get", "sandbox", name, "-o", "json")
    if code:
        return st
    spec = ((json.loads(out).get("spec") or {}).get("podTemplate") or {}).get("spec") or {}
    if not spec.get("runtimeClassName"):
        return st
    ops = [{"op": "remove", "path": "/spec/podTemplate/spec/runtimeClassName"},
           {"op": "add", "path": "/spec/podTemplate/spec/automountServiceAccountToken", "value": False},
           {"op": "add", "path": "/spec/podTemplate/spec/securityContext", "value": POD_SECURITY},
           {"op": "add", "path": "/spec/podTemplate/spec/containers/0/securityContext", "value": CONTAINER_SECURITY}]
    code, out = await _kubectl("patch", "sandbox", name, "--type", "json", "-p", json.dumps(ops))
    if code:
        raise SandboxError(f"Could not move sandbox {name} off Kata: {out.strip()[-400:]}")
    if st == "suspended":
        return st
    _ready.discard(name)
    await _kubectl("patch", "sandbox", name, "--type", "merge", "-p", '{"spec":{"operatingMode":"Suspended"}}')
    for _ in range(60):  # its pod goes away; the next start makes one from the new template
        code, out = await _kubectl("get", "pod", name, "-o", "name")
        if code and "NotFound" in out:
            break
        await asyncio.sleep(2)
    return "suspended"


async def ensure(server: dict[str, Any], wait_seconds: int = 180) -> str:
    """Create or resume the server's sandbox and wait until it is ready. Returns its name."""
    name = sandbox_name(server)
    st = await state(server)
    if st in ("running", "starting", "suspended"):
        st = await _off_kata(name, st)
    if st == "missing":
        code, out = await _kubectl("apply", "-f", "-", stdin=json.dumps(manifest(name, server)))
        if code:
            raise SandboxError(f"Could not create sandbox {name}: {out.strip()[-400:]}")
    elif st == "suspended":
        code, out = await _kubectl("patch", "sandbox", name, "--type", "merge",
                                   "-p", '{"spec":{"operatingMode":"Running"}}')
        if code:
            raise SandboxError(f"Could not resume sandbox {name}: {out.strip()[-400:]}")
    elif st == "unknown":
        raise SandboxError(f"The sandbox cluster ({settings.sandbox_kube_context}) does not answer.")
    if st != "running":
        code, out = await _kubectl("wait", "--for=condition=Ready", f"sandbox/{name}", f"--timeout={wait_seconds}s",
                                   timeout=wait_seconds + 15)
        if code:
            raise SandboxError(f"Sandbox {name} is not ready after {wait_seconds}s: {out.strip()[-300:]}")
    return name


async def suspend(server: dict[str, Any]) -> None:
    """Stop the pod; the volume (and the clone in it) stays."""
    _ready.discard(sandbox_name(server))
    await _kubectl("patch", "sandbox", sandbox_name(server), "--type", "merge",
                   "-p", '{"spec":{"operatingMode":"Suspended"}}')


async def _execute(name: str, argv_command: str, timeout_seconds: int) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {_router_token()}", "X-Sandbox-ID": name,
               "X-Sandbox-Namespace": settings.sandbox_namespace, "X-Sandbox-Port": "8888",
               "X-Sandbox-Timeout": str(timeout_seconds + 15)}
    async with httpx.AsyncClient(timeout=timeout_seconds + 20) as client:
        for attempt in range(6):  # right after a (re)start the router may answer 502 for a few seconds
            resp = await client.post(f"{settings.sandbox_router_url.rstrip('/')}/execute",
                                     json={"command": argv_command}, headers=headers)
            if resp.status_code != 502 or attempt == 5:
                break
            await asyncio.sleep(1 + attempt)
    if resp.status_code != 200:
        raise SandboxError(f"sandbox router: HTTP {resp.status_code} {resp.text[:300]}")
    return resp.json()


def _wrap(command: str, work_dir: str, timeout_seconds: int, env: dict[str, str] | None) -> str:
    exports = "".join(f"export {k}={shlex.quote(v)}; " for k, v in (env or {}).items()
                      if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k))
    q = shlex.quote(work_dir)
    script = f"{exports}mkdir -p {q} && cd {q} && {{ {command}\n}}"
    inner = f"timeout -k 5 {int(timeout_seconds)} bash -c {shlex.quote(script)}"
    # Output goes to files, not to the runtime's pipe: a server the command starts in the background
    # (`npm run dev &`) would otherwise hold the pipe open and the call would hang until the router gives up.
    outer = ('o=$(mktemp) e=$(mktemp); ' + inner + ' >"$o" 2>"$e" </dev/null; rc=$?; '
             'cat "$o"; cat "$e" >&2; rm -f "$o" "$e"; exit $rc')
    return f"bash -c {shlex.quote(outer)}"


async def run(server: dict[str, Any], command: str, timeout_seconds: int = 30,
              env: dict[str, str] | None = None) -> tuple[int, str, str]:
    """(exit code, stdout, stderr) of a command in the server's workspace; 124 when it timed out."""
    name = await _prepared(server)
    work_dir = server.get("work_dir") or "/workspace"
    try:
        d = await _execute(name, _wrap(command, work_dir, timeout_seconds, env), timeout_seconds)
    except httpx.HTTPError as exc:
        _ready.discard(name)
        raise SandboxError(f"sandbox {name} did not answer: {exc}") from exc
    code = d.get("exit_code")
    stderr = d.get("stderr") or ""
    if code == 124:
        stderr += f"\nCommand timed out after {timeout_seconds}s."
    return (1 if code is None else int(code)), d.get("stdout") or "", stderr


async def write_file(server: dict[str, Any], rel_path: str, data: bytes) -> None:
    """Write a file in the workspace (chunks, so any size passes the argv limit)."""
    if rel_path.startswith("/") or ".." in Path(rel_path).parts:
        raise SandboxError("Path must stay inside the workspace")
    b64 = base64.b64encode(data).decode()
    q = shlex.quote(rel_path)
    tmp = shlex.quote(rel_path + ".jarvis-part")
    code, _, err = await run(server, f"mkdir -p \"$(dirname {q})\" && : > {tmp}", 20)
    for i in range(0, len(b64), CHUNK):
        if code:
            break
        code, _, err = await run(server, f"printf %s {shlex.quote(b64[i:i + CHUNK])} | base64 -d >> {tmp}", 20)
    if not code:
        code, _, err = await run(server, f"mv {tmp} {q}", 20)
    if code:
        raise SandboxError(f"Could not write {rel_path}: {err.strip()[-300:]}")


# ------------------------------------------------------------------ provisioning

def _owner(server: dict[str, Any]) -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT id, name, email FROM members WHERE id = ?",
                           (server.get("owner_member_id") or "",)).fetchone()
    if not row:
        raise SandboxError(f"Server {server['name']} has no owner: a sandbox is a member's workspace")
    return dict(row)


def reachable_url(url: str) -> str:
    """A URL as the sandboxes reach it: localhost/127.0.0.1 on this machine becomes sandbox_host_address."""
    parts = urlsplit(url)
    if parts.hostname not in ("localhost", "127.0.0.1"):
        return url
    netloc = settings.sandbox_host_address + (f":{parts.port}" if parts.port else "")
    return urlunsplit(parts._replace(netloc=netloc))


def _project(project_id: str) -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if not row:
        raise SandboxError(f"No project {project_id}")
    return dict(row)


def repo_access(project: dict[str, Any]) -> tuple[str, str] | None:
    """(clone URL, credential line for git's store) for a sandbox of this project, or None without a repository."""
    mode = project.get("git_mode") or "none"
    if mode == "none":
        return None
    if mode != "gitlab":
        raise SandboxError(f"Version control '{mode}' is no longer supported: the repository must be in GitLab")
    base = (project.get("git_base_url") or "").rstrip("/")
    path = (project.get("git_project_path") or "").strip("/")
    token = project.get("git_token") or ""
    if not (base and path and token):
        raise SandboxError("GitLab needs a base URL, a project path and a token")
    base = reachable_url(base)
    parts = urlsplit(base)
    return f"{base}/{path}.git", f"{parts.scheme}://oauth2:{token}@{parts.netloc}"


async def provision(server: dict[str, Any], name: str) -> str:
    """Give the sandbox its git identity and credentials and a clone of the repository. Returns a report line."""
    owner = _owner(server)
    access = repo_access(_project(server["project_id"]))
    work_dir = server.get("work_dir") or "/workspace"
    q = shlex.quote
    if access:
        url, credential = access
        repo = (
            "umask 077; "
            f"printf '%s\\n' {q(credential)} > \"$HOME/.git-credentials\"; "
            "git config --global credential.helper store; umask 022; "
            f"if [ -d {q(work_dir)}/.git ]; then git -C {q(work_dir)} remote set-url origin {q(url)}; "
            f"git -C {q(work_dir)} fetch -q origin; echo already-cloned; "
            f"else mkdir -p {q(work_dir)}; git clone -q {q(url)} {q(work_dir)}; echo cloned; fi; "
        )
    else:
        repo = f"mkdir -p {q(work_dir)}; "
    script = (
        "set -e; mkdir -p \"$HOME\"; "
        f"git config --global user.name {q(owner['name'])}; "
        f"git config --global user.email {q(owner['email'] or owner['id'] + '@localhost')}; "
        "git config --global init.defaultBranch main; git config --global pull.rebase false; "
        + repo +
        f"echo {q(server['project_id'])} > \"$HOME/.jarvis-provisioned\""
    )
    argv = f"timeout -k 5 120 bash -c {q(script)}"
    d = await _execute(name, argv, 120)
    if d.get("exit_code"):
        err = (d.get("stderr") or d.get("stdout") or "").strip()[-400:]
        if access:
            err = err.replace(access[1], "<credentials>")
        raise SandboxError(f"Provisioning {name} failed: {err}")
    if not access:
        return f"{server['name']}: sandbox {name} ready, no repository (workspace {work_dir}) as {owner['name']}"
    how = "already had the clone, fetched" if "already-cloned" in (d.get("stdout") or "") else "cloned"
    return f"{server['name']}: sandbox {name} ready, {how} {access[0]} into {work_dir} as {owner['name']}"


async def _prepared(server: dict[str, Any]) -> str:
    name = sandbox_name(server)
    if name in _ready:
        return name
    lock = _locks.setdefault(name, asyncio.Lock())
    async with lock:
        if name in _ready:
            return name
        await ensure(server)
        d = await _execute(name, READ_MARKER, 20)
        if (d.get("stdout") or "").strip() != server["project_id"]:
            await provision(server, name)
        _ready.add(name)
    return name


async def setup(server: dict[str, Any]) -> str:
    """For the code setup button: create/resume, then (re)provision. A new token replaces the old one."""
    name = await ensure(server)
    line = await provision(server, name)
    _ready.add(name)
    return line
