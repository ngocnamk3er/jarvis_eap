"""The ticket orchestrator: an LLM agent that runs one ticket from spec to verified on the first environment.

A person starts it on a ticket (Run in the ticket's thread). Each turn it gives work to the role agents with
`delegate` (they work in the ticket's thread, as when a person asks them) and ends with `wait_for` an event or
`finish` (agent_runner: mode "conductor"). Between turns it sleeps: watch() checks what it waits for (the CI result
of a merge request head, a merge, an environment running a version) and wakes it with what happened; a person
writing in the thread without tagging an agent wakes it too, whatever it waits for. Merging stays a person's.

One turn at a time per ticket. Stop takes effect after the turn in progress. A run has at most MAX_TURNS turns and
MAX_DELEGATIONS delegations, then it stops as blocked. A turn cut by a restart leaves the run waiting for a person.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import httpx

from app.config import settings
from app.db import get_conn, now_iso
from app.services.agent_runner import ORCHESTRATOR

log = logging.getLogger(__name__)

MAX_TURNS = 30
MAX_DELEGATIONS = 25
WAIT_LIMIT = {"ci": 45 * 60, "deploy": 30 * 60}  # seconds; then it is woken to decide what to do
ACTIVE = ("running", "waiting")

_tasks: dict[tuple[str, str], asyncio.Task] = {}


class Busy(Exception):
    """The orchestrator of this ticket is in the middle of a turn."""


# ------------------------------------------------------------------------------------------------ state

def _row(project_id: str, key: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        r = conn.execute("SELECT o.*, m.name AS started_by_name FROM orchestrations o LEFT JOIN members m "
                         "ON m.id = o.started_by WHERE o.project_id = ? AND o.thread_key = ?",
                         (project_id, key)).fetchone()
    if not r:
        return None
    row = dict(r)
    row["waiting"] = json.loads(row.pop("waiting_json") or "{}")
    return row


def get(project_id: str, key: str) -> dict[str, Any] | None:
    """The run as the API shows it."""
    row = _row(project_id, key)
    if not row:
        return None
    waiting = {k: v for k, v in row["waiting"].items() if k != "since"}
    return {"thread_key": key, "state": row["state"], "waiting": waiting, "turns": row["turns"],
            "delegations": row["delegations"], "started_by": row["started_by_name"] or "", "summary": row["summary"],
            "started_at": row["started_at"], "updated_at": row["updated_at"]}


def state(project_id: str, key: str) -> str:
    row = _row(project_id, key)
    return row["state"] if row else ""


def states(project_id: str) -> dict[str, str]:
    with get_conn() as conn:
        return {r[0]: r[1] for r in conn.execute(
            "SELECT thread_key, state FROM orchestrations WHERE project_id = ?", (project_id,)).fetchall()}


def _save(project_id: str, key: str, **fields: Any) -> None:
    if "waiting" in fields:
        fields["waiting_json"] = json.dumps(fields.pop("waiting"))
    sets = ", ".join(f"{k} = ?" for k in fields) + ", updated_at = ?"
    with get_conn() as conn:
        conn.execute(f"UPDATE orchestrations SET {sets} WHERE project_id = ? AND thread_key = ?",
                     (*fields.values(), now_iso(), project_id, key))


def _note(project_id: str, key: str, text: str) -> dict[str, Any]:
    from app.api.workspace import _insert_msg

    with get_conn() as conn:
        return _insert_msg(conn, project_id, key, "system", "Platform", ORCHESTRATOR, text)


# ------------------------------------------------------------------------------------------------ start, stop, wake

def start(project: dict[str, Any], key: str, member: dict[str, Any]) -> dict[str, Any]:
    """Start the orchestrator on a ticket, or start it again after it stopped, finished or is waiting."""
    pid = project["id"]
    row = _row(pid, key)
    if row and row["state"] == "running":
        raise Busy(f"The orchestrator of {key} is working; wait for its turn to end.")
    now = now_iso()
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO orchestrations (project_id, thread_key, state, waiting_json, turns, delegations, started_by,
                                           summary, started_at, updated_at)
               VALUES (?, ?, 'running', '{}', 0, 0, ?, '', ?, ?)
               ON CONFLICT (project_id, thread_key) DO UPDATE SET state = 'running', waiting_json = '{}', turns = 0,
                   delegations = 0, started_by = excluded.started_by, summary = '', started_at = excluded.started_at,
                   updated_at = excluded.updated_at""",
            (pid, key, member["id"], now, now))
    message = (f"{member['name']} started the orchestrator on {key}. Run the ticket from where it is now."
               if not row else
               f"{member['name']} started the orchestrator again on {key}. Look at where the ticket is now (its MR, "
               "CI and environments) before you delegate, and go on from there.")
    _spawn(pid, key, message)
    return get(pid, key) or {}


def stop(project_id: str, key: str, member: dict[str, Any]) -> dict[str, Any]:
    row = _row(project_id, key)
    if not row:
        raise LookupError(f"No orchestrator has run on {key}")
    if row["state"] in ACTIVE:
        _save(project_id, key, state="stopped", waiting={},
              summary=f"Stopped by {member['name']}" + (" (after the turn in progress)" if row["state"] == "running" else ""))
        _note(project_id, key, f"{member['name']} stopped the orchestrator"
              + (": the turn in progress finishes, then nothing more starts." if row["state"] == "running" else "."))
    return get(project_id, key) or {}


def wake_for_human(project_id: str, key: str, msg: dict[str, Any]) -> bool:
    """A person wrote in the thread without tagging an agent: wake a sleeping orchestrator with it."""
    row = _row(project_id, key)
    if not row or row["state"] != "waiting":
        return False
    _spawn(project_id, key, f"[{msg['sender_name']}, {msg['role']}]: {msg['content']}", skip_msg_id=msg["id"])
    return True


def _spawn(project_id: str, key: str, message: str, skip_msg_id: str | None = None) -> None:
    _save(project_id, key, state="running")
    task = asyncio.create_task(_run(project_id, key, message, skip_msg_id))
    _tasks[(project_id, key)] = task
    task.add_done_callback(lambda _t: _tasks.pop((project_id, key), None))


async def _run(project_id: str, key: str, message: str, skip_msg_id: str | None) -> None:
    """One orchestrator turn, then what wakes it next (or that it is done)."""
    from app.api.workspace import _agent_turn, _load_project

    try:
        project = _load_project(project_id)
        row = _row(project_id, key) or {}
        with get_conn() as conn:
            member = conn.execute("SELECT * FROM members WHERE id = ?", (row.get("started_by"),)).fetchone()
        if not member:
            raise RuntimeError("the member who started it is no longer in the project")
        if skip_msg_id is None:
            skip_msg_id = _note(project_id, key, message)["id"]
        res = await _agent_turn(project, key, ORCHESTRATOR, message, dict(member), requested_server_id=None,
                                via_handoff=False, skip_msg_id=skip_msg_id)
    except Exception as exc:  # the model, Jira or a delegated agent failed: say so, do not retry on its own
        log.exception("orchestrator %s %s", project_id, key)
        _save(project_id, key, state="blocked", waiting={}, summary=f"Turn failed: {type(exc).__name__}: {exc}"[:500])
        _note(project_id, key, f"The orchestrator's turn failed ({type(exc).__name__}: {str(exc)[:300]}). "
                               "Run it again when the cause is fixed.")
        return

    row = _row(project_id, key) or {}
    turns, delegations = row.get("turns", 0) + 1, row.get("delegations", 0) + res.ctx.delegations
    if row.get("state") != "running":  # stopped during the turn
        _save(project_id, key, turns=turns, delegations=delegations)
        return
    step = next((e for e in reversed(res.ctx.events) if e["type"] in ("wait", "finish")), None)
    if step and step["type"] == "finish":
        _save(project_id, key, state=step["outcome"], waiting={}, summary=step["summary"][:2000],
              turns=turns, delegations=delegations)
        return
    if turns >= MAX_TURNS or delegations >= MAX_DELEGATIONS:
        why = f"limit reached ({turns} turns, {delegations} delegations)"
        _save(project_id, key, state="blocked", waiting={}, summary=why, turns=turns, delegations=delegations)
        _note(project_id, key, f"The orchestrator stopped: {why}. Look at the ticket and run it again if it should go on.")
        return
    if step:
        waiting = {k: v for k, v in step.items() if k != "type"}
    else:
        waiting = {"event": "human", "question": "The orchestrator ended its turn without a next step: tell it how "
                                                 "to go on."}
    waiting["since"] = time.time()
    _save(project_id, key, state="waiting", waiting=waiting, turns=turns, delegations=delegations)
    if waiting["event"] == "human":
        _note(project_id, key, f"The orchestrator waits for a person: {waiting['question']} "
                               "Answer in this thread without tagging an agent.")


def recover() -> None:
    """At startup: a turn cut by the restart leaves its run waiting for a person (it may have half-done work)."""
    with get_conn() as conn:
        keys = conn.execute("SELECT project_id, thread_key FROM orchestrations WHERE state = 'running'").fetchall()
    for pid, key in keys:
        _save(pid, key, state="waiting", waiting={"event": "human", "since": time.time(), "question":
                                                  "The platform restarted during my turn: tell me to go on."})
        _note(pid, key, "The platform restarted while the orchestrator was working. Write in this thread (or Run "
                        "it again) to let it go on.")


# ------------------------------------------------------------------------------------------------ events

async def _event(row: dict[str, Any]) -> str | None:
    """What happened that the run waits for, as the message that wakes it; None while nothing has."""
    from app.api.workspace import _load_project
    from app.services import builder, deploy
    from app.services.code_host import code_host_for

    w = row["waiting"]
    kind = w.get("event")
    if kind not in ("ci", "merge", "deploy"):
        return None
    project = _load_project(row["project_id"])
    if kind in ("ci", "merge"):
        host = code_host_for(project)
        iid = int(w["mr_iid"])
        mr = await host.get_mr(iid)
        if kind == "ci":
            if mr.state != "opened":
                return f"MR !{iid} is {mr.state}: there is no CI result to wait for."
            if mr.pipeline in ("success", "failed"):
                text = f"CI of MR !{iid} at {mr.sha[:7]}: {mr.pipeline.upper()}."
                if mr.pipeline == "failed" and mr.pipeline_log:
                    text += f"\nCI log (end):\n{mr.pipeline_log[-1500:]}"
                return text
        elif mr.state == "merged":
            sha = (await host.branch_sha(mr.target_branch) or "")[:7]
            return (f"MR !{iid} was merged into {mr.target_branch} by {mr.merged_by or 'a maintainer'}; "
                    f"{mr.target_branch} is now at {sha}. CI tests, builds and deploys it.")
        elif mr.state == "closed":
            return f"MR !{iid} was closed without being merged."
    else:
        cfg = deploy.deploy_config(project) or {}
        env = next((e for e in cfg.get("envs", []) if e["name"] == w["environment"]), None)
        if not env:
            return f"Environment {w['environment']} no longer exists."
        async with httpx.AsyncClient(timeout=5) as client:
            h = await deploy._health(client, env, deploy.health_path(cfg))
        if h["ok"] and h["version"][:7] == w["version"]:
            return f"{env['name']} ({env['url']}) runs {w['version']} and is healthy."
        failed = next((b for b in builder.list_builds(row["project_id"], 20)
                       if b["kind"] == "ci" and b["sha"].startswith(w["version"]) and b["state"] == "failed"), None)
        if failed:
            full = builder.get_build(row["project_id"], failed["number"]) or {}
            return (f"The CI build of {w['version']} failed (build #{failed['number']}: {failed['detail']}), so "
                    f"{env['name']} still runs {h['version'] or '?'}.\nLog (end):\n{(full.get('log') or '')[-1500:]}")
    limit = WAIT_LIMIT.get(kind)
    if limit and time.time() - float(w.get("since") or time.time()) > limit:
        return (f"Still nothing after {limit // 60} minutes of waiting for {kind}"
                + (f" on MR !{w.get('mr_iid')}" if w.get("mr_iid") else f" ({w.get('environment')} to run "
                                                                         f"{w.get('version')})")
                + ". Look at it with your tools and decide.")
    return None


async def check_all() -> None:
    with get_conn() as conn:
        rows = conn.execute("SELECT project_id, thread_key FROM orchestrations WHERE state = 'waiting'").fetchall()
    for pid, key in rows:
        if (pid, key) in _tasks:
            continue
        row = _row(pid, key)
        if not row or row["state"] != "waiting":
            continue
        try:
            message = await _event(row)
        except Exception as exc:  # GitLab or an environment unreachable: look again next time
            log.warning("orchestrator %s %s: event check failed: %s", pid, key, exc)
            continue
        if message:
            _spawn(pid, key, message)


async def watch() -> None:
    while True:
        await asyncio.sleep(settings.orchestrator_seconds)
        try:
            await check_all()
        except Exception:
            log.exception("orchestrator watch")
