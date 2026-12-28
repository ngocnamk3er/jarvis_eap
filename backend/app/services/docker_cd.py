"""Docker as a project's CD tool: the platform does what ArgoCD does for the other projects.

The GitOps repository stays the record of what runs where: overlays/<env>/kustomization.yaml, written by the platform
(services/environments.py) and with the version lines changed by Jenkins (CI after a merge, the release job). Here the
platform makes the Docker containers on the machine it runs on match it, as ArgoCD makes a cluster match it:

- one container per overlay, named jarvis-<app>-<env>, running <image>:<version> with APP_ENV and APP_VERSION set
  (what the overlay's ConfigMap gives a pod), published on <bind address>:<the overlay's port> -> the app's port,
  restarted by Docker when it stops (--restart unless-stopped);
- a container whose overlay changed (another version or port) is replaced; one whose overlay is gone is removed;
  one stopped by hand is started again (ArgoCD's self-heal);
- an overlay still waiting for its first build (version 0000000) gets no container yet.

CI builds the images on the same Docker (the platform's own CI, services/builder.py; or Jenkins with the socket
mounted, infra/jenkins), so nothing is pushed or pulled.
The containers carry labels (jarvis.project, jarvis.env, jarvis.image, jarvis.port, jarvis.bind) and only containers
with the project's label are ever touched. watch() looks every settings.docker_cd_seconds, and at once after the
platform itself commits to a Docker project's GitOps repository (kick()). A repository that cannot be read changes
nothing: "unreadable" is never taken for "no environments".

One platform process does this (the one with the Docker socket); it is not meant for a backend in a cluster.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from app.config import settings
from app.db import get_conn, now_iso

log = logging.getLogger(__name__)

PREFIX = "jarvis-"
WAITING = "0000000"  # environments.NO_VERSION_YET: the overlay waits for its first CI build


class DockerError(Exception):
    pass


# project id -> environment -> {"state": running | waiting | error | restarting, "detail": ..., "at": ...}
_state: dict[str, dict[str, dict[str, str]]] = {}
_kicked = False


def is_docker(cfg: dict[str, Any] | None) -> bool:
    return (cfg or {}).get("cd") == "docker"


def kick() -> None:
    """Look at the Docker projects now (called after the platform commits to one's GitOps repository)."""
    global _kicked
    _kicked = True


def env_state(project_id: str, env: str) -> dict[str, str] | None:
    return (_state.get(project_id) or {}).get(env)


# ------------------------------------------------------------------------------------------------ what Git asks for

def parse_overlay(text: str) -> dict[str, Any]:
    """The four things a container needs from an overlay: image name, version, port; '' / 0 when missing."""
    tag = re.search(r'^\s*newTag:\s*"?([0-9A-Za-z._-]+)"?\s*$', text, re.M)
    name = re.search(r"^\s*newName:\s*(\S+)\s*$", text, re.M)
    port = re.search(r"path:\s*/spec/ports/0/nodePort\s*\n\s*value:\s*(\d+)", text)
    return {"tag": tag.group(1) if tag else "", "image_name": name.group(1) if name else "",
            "port": int(port.group(1)) if port else 0}


def container_name(cfg: dict[str, Any], env: str) -> str:
    return f"{PREFIX}{cfg['app_name']}-{env}"


def app_port(cfg: dict[str, Any]) -> int:
    return int(((cfg.get("pipeline") or {}).get("ctx") or {}).get("app_port") or 8080)


def desired(cfg: dict[str, Any], overlays: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Environment -> the container it should have (None-like {"waiting": True} while it has no version)."""
    out: dict[str, dict[str, Any]] = {}
    for env, text in overlays.items():
        o = parse_overlay(text)
        if not o["tag"] or o["tag"] == WAITING:
            out[env] = {"env": env, "waiting": True}
            continue
        out[env] = {"env": env, "waiting": False, "name": container_name(cfg, env),
                    "image": f"{o['image_name'] or cfg['image']}:{o['tag']}", "tag": o["tag"],
                    "port": o["port"], "bind": cfg.get("bind_address") or "0.0.0.0"}
    return out


def plan(want: dict[str, dict[str, Any]], have: list[dict[str, str]]) -> list[tuple[str, dict[str, Any]]]:
    """What to do to make the project's containers (have: name, state, env, image, port, bind) match want.
    ("run", spec): make or replace the environment's container; ("remove", container): its overlay is gone."""
    by_env = {c["env"]: c for c in have}
    actions: list[tuple[str, dict[str, Any]]] = []
    for env, w in want.items():
        if w["waiting"]:
            continue
        c = by_env.get(env)
        same = c and (c["image"], c["port"], c["bind"]) == (w["image"], str(w["port"]), w["bind"])
        if not same or c["state"] not in ("running", "restarting"):
            actions.append(("run", w))
    for c in have:
        if c["env"] not in want:
            actions.append(("remove", c))
    return actions


# ------------------------------------------------------------------------------------------------ Docker

async def _docker(*args: str, timeout: float = 120) -> tuple[int, str, str]:
    try:
        proc = await asyncio.create_subprocess_exec("docker", *args, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
    except FileNotFoundError as exc:
        raise DockerError("the docker command is not installed where the platform runs") from exc
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError as exc:
        proc.kill()
        raise DockerError(f"docker {args[0]} took longer than {timeout:.0f}s") from exc
    return proc.returncode or 0, out.decode().strip(), err.decode().strip()


async def check() -> str:
    """Whether the platform can use Docker here (for the creation form)."""
    rc, out, err = await _docker("version", "--format", "{{.Server.Version}}", timeout=15)
    if rc != 0:
        raise DockerError(f"the platform cannot use Docker: {err[:300] or out[:300]}")
    return f"Docker {out} on the machine the platform runs on"


async def containers(project_key: str) -> list[dict[str, str]]:
    fmt = '{{.Names}}|{{.State}}|{{.Label "jarvis.env"}}|{{.Label "jarvis.image"}}|{{.Label "jarvis.port"}}|' \
          '{{.Label "jarvis.bind"}}'
    rc, out, err = await _docker("ps", "-a", "--filter", f"label=jarvis.project={project_key}", "--format", fmt)
    if rc != 0:
        raise DockerError(f"docker ps failed: {err[:300]}")
    rows = []
    for line in out.splitlines():
        parts = line.split("|")
        if len(parts) == 6:
            rows.append(dict(zip(("name", "state", "env", "image", "port", "bind"), parts)))
    return rows


async def _run(cfg: dict[str, Any], key: str, w: dict[str, Any]) -> tuple[str, str]:
    rc, _, _ = await _docker("image", "inspect", "--format", "{{.Id}}", w["image"], timeout=30)
    if rc != 0:  # the old container (if any) keeps running, as pods do when a new image cannot be pulled
        return "error", f"image {w['image']} is not on this machine (did Jenkins build it on this Docker?)"
    await _docker("rm", "-f", w["name"], timeout=60)
    port = app_port(cfg)
    rc, out, err = await _docker(
        "run", "-d", "--name", w["name"], "--restart", "unless-stopped",
        "-p", f"{w['bind']}:{w['port']}:{port}",
        "-e", f"APP_ENV={w['env']}", "-e", f"APP_VERSION={w['tag']}",
        "--label", f"jarvis.project={key}", "--label", f"jarvis.env={w['env']}",
        "--label", f"jarvis.image={w['image']}", "--label", f"jarvis.port={w['port']}",
        "--label", f"jarvis.bind={w['bind']}", "--label", "jarvis.managed-by=jarvis-platform",
        w["image"])
    if rc != 0:
        return "error", f"docker run failed: {(err or out)[:300]}"
    return "running", f"{w['image']} on {w['bind']}:{w['port']} (container {w['name']})"


async def reconcile(project: dict[str, Any], cfg: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Make one project's containers match its GitOps repository. Returns (and keeps) each environment's state."""
    from app.services import environments

    key = project["key"].lower()
    states: dict[str, dict[str, str]] = {}
    try:
        overlays = await asyncio.to_thread(environments._overlays, cfg, True)
    except environments.EnvError as exc:  # nothing is changed when the repository cannot be read
        for e in cfg.get("envs") or []:
            states[e["name"]] = {"state": "error", "detail": f"GitOps repository not read: {exc}", "at": now_iso()}
        _state[project["id"]] = states
        return states
    want = desired(cfg, overlays)
    try:
        have = await containers(key)
        actions = plan(want, have)
    except DockerError as exc:
        for env in want:
            states[env] = {"state": "error", "detail": str(exc), "at": now_iso()}
        _state[project["id"]] = states
        return states
    done: dict[str, tuple[str, str]] = {}
    for what, item in actions:
        try:
            if what == "run":
                log.info("docker cd %s: %s -> %s", key, item["env"], item["image"])
                done[item["env"]] = await _run(cfg, key, item)
            else:
                log.info("docker cd %s: remove %s (overlay gone)", key, item["name"])
                await _docker("rm", "-f", item["name"], timeout=60)
        except DockerError as exc:
            if what == "run":
                done[item["env"]] = ("error", str(exc))
    have_by_env = {c["env"]: c for c in have}
    for env, w in want.items():
        if env in done:
            state, detail = done[env]
        elif w["waiting"]:
            state, detail = "waiting", "waiting for the first CI build"
        elif have_by_env.get(env, {}).get("state") == "restarting":
            state, detail = "restarting", f"{w['image']} keeps stopping (docker logs {w['name']})"
        else:
            state, detail = "running", f"{w['image']} on {w['bind']}:{w['port']} (container {w['name']})"
        states[env] = {"state": state, "detail": detail, "at": now_iso()}
    _state[project["id"]] = states
    return states


def _docker_projects() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM projects WHERE deploy_json <> ''").fetchall()
    out = []
    for r in rows:
        try:
            if json.loads(r["deploy_json"]).get("cd") == "docker":
                out.append(dict(r))
        except (TypeError, ValueError):
            continue
    return out


async def reconcile_all() -> None:
    from app.services.deploy import deploy_config

    for project in await asyncio.to_thread(_docker_projects):
        cfg = deploy_config(project)
        if cfg and cfg.get("gitops_repo"):
            try:
                await reconcile(project, cfg)
            except Exception:  # noqa: BLE001 - one project's trouble must not stop the others
                log.exception("docker cd of %s", project["key"])


async def watch() -> None:
    global _kicked
    while True:
        _kicked = False
        try:
            await reconcile_all()
        except Exception:  # noqa: BLE001 - keep watching
            log.exception("docker cd")
        waited = 0.0
        while waited < settings.docker_cd_seconds and not _kicked:
            await asyncio.sleep(0.5)
            waited += 0.5
