"""A project's workspace: its Jira link, its issues, and one chat thread per issue plus the project thread."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.config import settings
from app.db import PROJECT_THREAD, get_conn, new_id, now_iso
from app.models import (
    HandoffDecision,
    IssueCreate,
    IssueOut,
    IssueTransition,
    JiraConfigOut,
    JiraConfigUpdate,
    OrchestrationOut,
    ThreadChatRequest,
    ThreadChatResponse,
    ThreadMessageOut,
    ThreadOut,
    ToolCallRecord,
)
from app.services.agent_runner import (
    NO_SHELL_ROLES,
    ORCHESTRATOR,
    TurnContext,
    _execute_tool,
    choose_server_for_role,
    detect_target_role,
    mcp_slug,
    needs_approval,
    run_agent_turn,
)
from app.services import live, orchestrator, project_setup
from app.services.code_host import CodeHostError, MergeRequest, code_host_for, git_env
from app.services.deploy import auto_envs, deploy_config, qa_env, rollout_by, trigger_ci
from app.services.jira_client import MOCK_STATUSES, Issue, JiraError, jira_for

router = APIRouter(prefix="/api/projects/{project_id}", tags=["workspace"])


def _project(conn, project_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Project not found")
    return dict(row)


def _load_project(project_id: str) -> dict[str, Any]:
    with get_conn() as conn:
        return _project(conn, project_id)


def _jira(project: dict[str, Any]):
    try:
        return jira_for(project)
    except JiraError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _jira_http_error(exc: JiraError) -> HTTPException:
    return HTTPException(status_code=502, detail=str(exc))


def _config_out(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "jira_mode": p["jira_mode"],
        "jira_base_url": p["jira_base_url"],
        "jira_email": p["jira_email"],
        "jira_project_key": p["jira_project_key"],
        "has_token": bool(p["jira_api_token"]),
        "status_map": json.loads(p["jira_status_map_json"] or "{}"),
    }


# ---------------------------------------------------------------- Jira link

@router.get("/jira", response_model=JiraConfigOut)
def get_jira_config(project_id: str):
    return _config_out(_load_project(project_id))


@router.put("/jira", response_model=JiraConfigOut)
def update_jira_config(project_id: str, body: JiraConfigUpdate):
    with get_conn() as conn:
        current = _project(conn, project_id)
        if current.get("template") and any(
                v is not None and v.strip().rstrip("/") != current[k]
                for k, v in (("jira_mode", body.jira_mode), ("jira_base_url", body.jira_base_url))):
            raise HTTPException(status_code=409, detail="The tools were fixed when this project was created from its template: the ticket system cannot be changed")
        updates: dict[str, Any] = {}
        for f in ("jira_mode", "jira_base_url", "jira_email"):
            v = getattr(body, f)
            if v is not None:
                updates[f] = v.strip()
        if body.jira_project_key is not None:
            updates["jira_project_key"] = body.jira_project_key.strip().upper()
        if body.jira_api_token:  # empty keeps the stored token
            updates["jira_api_token"] = body.jira_api_token.strip()
        if body.status_map is not None:
            updates["jira_status_map_json"] = json.dumps({k: v.strip() for k, v in body.status_map.items() if v.strip()})
        if updates:
            conn.execute(
                f"UPDATE projects SET {', '.join(f'{k} = ?' for k in updates)} WHERE id = ?",
                [*updates.values(), project_id],
            )
        return _config_out(_project(conn, project_id))


@router.post("/jira/test")
async def test_jira(project_id: str):
    project = _load_project(project_id)
    try:
        jira = jira_for(project)
        who = await jira.whoami()
        issues = await jira.search("", limit=5)
    except JiraError as exc:
        return {"ok": False, "detail": str(exc)}
    return {"ok": True, "detail": f"Connected as {who}. Project {jira.key}: found {len(issues)} recent issue(s)."}


# ---------------------------------------------------------------- issues

@router.get("/issues")
async def list_issues(project_id: str, jql: str = ""):
    project = _load_project(project_id)
    jira = _jira(project)
    try:
        issues = await jira.search(jql, limit=100)
    except JiraError as exc:
        raise _jira_http_error(exc) from exc
    # Mock knows its workflow order; for real Jira the board orders by status category.
    statuses = [name for _, name, _ in MOCK_STATUSES] if jira.mode == "mock" else []
    return {"mode": jira.mode, "jira_key": jira.key, "statuses": statuses, "issues": [i.to_dict() for i in issues]}


@router.post("/issues", response_model=IssueOut)
async def create_issue(project_id: str, body: IssueCreate):
    jira = _jira(_load_project(project_id))
    try:
        return (await jira.create(body.summary, body.description, body.issue_type)).to_dict()
    except JiraError as exc:
        raise _jira_http_error(exc) from exc


@router.get("/issues/{key}", response_model=IssueOut)
async def get_issue(project_id: str, key: str):
    jira = _jira(_load_project(project_id))
    try:
        return (await jira.get(key)).to_dict()
    except JiraError as exc:
        raise _jira_http_error(exc) from exc


@router.get("/issues/{key}/transitions")
async def list_transitions(project_id: str, key: str):
    jira = _jira(_load_project(project_id))
    try:
        return {"statuses": await jira.transitions(key)}
    except JiraError as exc:
        raise _jira_http_error(exc) from exc


@router.post("/issues/{key}/transition", response_model=IssueOut)
async def transition_issue(project_id: str, key: str, body: IssueTransition):
    jira = _jira(_load_project(project_id))
    try:
        await jira.transition(key, body.status)
        return (await jira.get(key)).to_dict()
    except JiraError as exc:
        raise _jira_http_error(exc) from exc


# ---------------------------------------------------------------- threads
#
# A ticket thread is worked by one role agent at a time. Agents pass the ticket on with the `handoff` tool:
# the next agent starts at once (up to MAX_CHAIN turns per request), except for work on STAGING/PRODUCTION or
# for DEVOPS, which waits in the thread as a pending handoff until a human approves it.
# The project thread is answered by the PM agent as coordinator: it delegates one ticket at a time to a role
# agent, which works in that ticket's thread and reports back.

MAX_CHAIN = 3


def _key(thread_key: str) -> str:
    return thread_key if thread_key == PROJECT_THREAD else thread_key.upper()


def _row_to_msg(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "thread_key": row["thread_key"],
        "sender_type": row["sender_type"],
        "sender_name": row["sender_name"],
        "role": row["role"],
        "content": row["content"],
        "tool_calls": json.loads(row["tool_calls_json"] or "[]"),
        "target_server_id": row["target_server_id"],
        "created_at": row["created_at"],
        "thinking": row["thinking"] or "",
    }


def _thread_out(row, orch: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "thread_key": row["thread_key"],
        "active_role": row["active_role"],
        "updated_at": row["updated_at"],
        "pending_handoff": json.loads(row["pending_handoff_json"]) if row["pending_handoff_json"] else None,
        "orchestration": (orch or {}).get(row["thread_key"], ""),
    }


@router.get("/threads", response_model=list[ThreadOut])
def list_threads(project_id: str):
    orch = orchestrator.states(project_id)
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM threads WHERE project_id = ? ORDER BY updated_at DESC", (project_id,)
        ).fetchall()
        return [_thread_out(r, orch) for r in rows]


# ---------------------------------------------------------------- the ticket orchestrator (services/orchestrator.py)

@router.get("/threads/{thread_key}/orchestrator", response_model=OrchestrationOut)
def get_orchestrator(project_id: str, thread_key: str):
    out = orchestrator.get(project_id, _key(thread_key))
    if not out:
        raise HTTPException(status_code=404, detail="No orchestrator has run on this ticket")
    return out


@router.post("/threads/{thread_key}/orchestrator", response_model=OrchestrationOut)
async def start_orchestrator(project_id: str, thread_key: str, body: HandoffDecision):
    """Run the orchestrator on this ticket (again): it delegates to the role agents until the ticket is verified."""
    key = _key(thread_key)
    if key == PROJECT_THREAD:
        raise HTTPException(status_code=400, detail="The orchestrator runs one ticket: open a ticket's thread")
    with get_conn() as conn:
        project = _project(conn, project_id)
        sender = _sender(conn, project_id, body.sender_member_id)
    if not settings.llm_api_key.strip():
        raise HTTPException(status_code=400, detail="No model is configured (LLM_API_KEY)")
    try:
        await _jira(project).get(key)
    except JiraError as exc:
        raise _jira_http_error(exc) from exc
    try:
        return orchestrator.start(project, key, sender)
    except orchestrator.Busy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/threads/{thread_key}/orchestrator/stop", response_model=OrchestrationOut)
def stop_orchestrator(project_id: str, thread_key: str, body: HandoffDecision):
    with get_conn() as conn:
        _project(conn, project_id)
        sender = _sender(conn, project_id, body.sender_member_id)
    try:
        return orchestrator.stop(project_id, _key(thread_key), sender)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/threads/{thread_key}/messages", response_model=list[ThreadMessageOut])
def list_thread_messages(project_id: str, thread_key: str):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM thread_messages WHERE project_id = ? AND thread_key = ? ORDER BY created_at ASC",
            (project_id, _key(thread_key)),
        ).fetchall()
        return [_row_to_msg(r) for r in rows]


LIVE_CONNECTION_SECONDS = 25  # then the browser reconnects (EventSource does it by itself) and gets a fresh snapshot
LIVE_PING_SECONDS = 10


@router.get("/threads/{thread_key}/live")
async def thread_live(project_id: str, thread_key: str, request: Request):
    """Server-sent events: what the agents are doing in this thread right now (services/live.py).

    A connection is kept LIVE_CONNECTION_SECONDS at most: uvicorn waits for open responses before it stops or
    reloads, so a stream that never ends would hold every restart. The browser reconnects and gets a snapshot of the
    runs still going, so nothing is lost but the events of the moment in between, which the snapshot covers."""
    key = _key(thread_key)

    async def events():
        queue = live.subscribe(project_id, key)
        try:
            yield "retry: 1000\n\n"
            yield _sse({"type": "snapshot", "runs": live.snapshot(project_id, key)})
            loop = asyncio.get_running_loop()
            until = loop.time() + LIVE_CONNECTION_SECONDS
            while (left := until - loop.time()) > 0:
                if await request.is_disconnected():
                    return
                try:
                    yield _sse(await asyncio.wait_for(queue.get(), min(LIVE_PING_SECONDS, left)))
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            live.unsubscribe(project_id, key, queue)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


def _sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, default=str)}\n\n"


def _insert_msg(conn, project_id: str, thread_key: str, sender_type: str, sender_name: str, role: str,
                content: str, tool_calls: list[dict[str, Any]] | None = None, server_id: str | None = None,
                thinking: str = "") -> dict[str, Any]:
    mid = new_id("msg")
    conn.execute(
        """INSERT INTO thread_messages (id, project_id, thread_key, sender_type, sender_name, role,
                                        content, tool_calls_json, target_server_id, created_at, thinking)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (mid, project_id, thread_key, sender_type, sender_name, role, content, json.dumps(tool_calls or []),
         server_id, now_iso(), thinking),
    )
    msg = _row_to_msg(conn.execute("SELECT * FROM thread_messages WHERE id = ?", (mid,)).fetchone())
    live.publish(project_id, thread_key, {"type": "message", "message": msg})  # browsers add it without a reload
    return msg


_KEEP = object()


def _set_thread(conn, project_id: str, thread_key: str, *, active_role: str | None = None, pending: Any = _KEEP,
                new_thread_role: str = "PO") -> None:
    """Update a thread's state; `new_thread_role` is who holds a thread this call creates without an active role."""
    conn.execute(
        "INSERT INTO threads (project_id, thread_key, active_role, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (project_id, thread_key) DO NOTHING",
        (project_id, thread_key, active_role or new_thread_role, now_iso()),
    )
    sets, vals = ["updated_at = ?"], [now_iso()]
    if active_role:
        sets.append("active_role = ?")
        vals.append(active_role)
    if pending is not _KEEP:
        sets.append("pending_handoff_json = ?")
        vals.append(json.dumps(pending) if pending else "")
    conn.execute(f"UPDATE threads SET {', '.join(sets)} WHERE project_id = ? AND thread_key = ?",
                 [*vals, project_id, thread_key])


def _pending(project_id: str, thread_key: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT pending_handoff_json FROM threads WHERE project_id = ? AND thread_key = ?", (project_id, thread_key)
        ).fetchone()
    return json.loads(row[0]) if row and row[0] else None


def _sender(conn, project_id: str, member_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM members WHERE id = ? AND project_id = ?", (member_id, project_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Sender is not a member of this project")
    return dict(row)


def _agent_cfg(conn, project_id: str, role: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM agent_configs WHERE project_id = ? AND role = ? LIMIT 1", (project_id, role)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"No {role} agent in this project")
    return dict(row)


def _servers(conn, project_id: str) -> list[dict[str, Any]]:
    return [
        {**dict(r), "read_only": bool(r["read_only"])}
        for r in conn.execute("SELECT * FROM servers WHERE project_id = ?", (project_id,)).fetchall()
    ]


def _server_for_handoff(project_id: str, role: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        cfg = _agent_cfg(conn, project_id, role)
        servers = _servers(conn, project_id)
    return choose_server_for_role(role, True, None, cfg.get("default_server_id"), servers)


@dataclass
class TurnResult:
    agent_msg: dict[str, Any]
    ctx: TurnContext
    role: str
    agent_name: str
    server: dict[str, Any] | None
    issue: Issue | None
    llm_mode: str
    notes: list[dict[str, Any]]  # platform notes the turn added after the agent's reply


_MOCK_CATEGORY = {name.lower(): cat for _, name, cat in MOCK_STATUSES}


def _should_move(jira_mode: str, issue: Issue, target: str) -> bool:
    """Whether work arriving at a role moves the ticket to that role's status.

    Never out of a done status (handing a closed ticket to PM must not reopen it), and never from work in progress
    back to a to-do status like Backlog. Back from In Review / In QA to In Progress is fine: that is a rework loop.
    """
    if target.lower() == issue.status.lower() or issue.status_category == "done":
        return False
    if jira_mode == "mock" and issue.status_category == "in_progress":
        return _MOCK_CATEGORY.get(target.lower()) != "todo"
    return True


async def _agent_turn(project: dict[str, Any], thread_key: str, role: str, message: str, sender: dict[str, Any], *,
                      requested_server_id: str | None, via_handoff: bool, skip_msg_id: str | None,
                      human_request: str = "") -> TurnResult:
    """One role agent's turn in one thread. `message` is what it is asked; skip_msg_id is that message in history."""
    project_id = project["id"]
    if role == ORCHESTRATOR:
        return await _orchestrator_turn(project, thread_key, message, sender, skip_msg_id)
    with get_conn() as conn:
        agent_cfg = _agent_cfg(conn, project_id, role)
        enabled_mcps = [
            {
                "id": r["id"],
                "name": r["name"],
                "url": r["url"],
                "headers": json.loads(r["headers_json"] or "{}"),
                "discovered_tools": json.loads(r["discovered_tools_json"] or "[]"),
                "allowed_tools": json.loads(r["allowed_tools_json"] or "[]"),
                "tool_schemas": json.loads(r["tool_schemas_json"] or "[]"),
            }
            for r in conn.execute(
                "SELECT * FROM mcp_servers WHERE member_id = ? AND enabled = 1", (agent_cfg["member_id"],)
            ).fetchall()
        ] + project_setup.mcps_for_role(conn, project_id, agent_cfg["role"])
        all_servers = _servers(conn, project_id)
        history = [
            _row_to_msg(r)
            for r in conn.execute(
                "SELECT * FROM thread_messages WHERE project_id = ? AND thread_key = ? ORDER BY created_at ASC",
                (project_id, thread_key),
            ).fetchall()
            if r["id"] != skip_msg_id
        ]

    try:
        jira = jira_for(project)
    except JiraError:
        jira = None
    issue: Issue | None = None
    if thread_key != PROJECT_THREAD:
        if not jira:
            raise HTTPException(status_code=400, detail="Connect this project to Jira first (Jira Connection).")
        try:
            issue = await jira.get(thread_key)
        except JiraError as exc:
            raise _jira_http_error(exc) from exc

    server = choose_server_for_role(role, via_handoff, requested_server_id, agent_cfg.get("default_server_id"), all_servers)
    if issue:
        mode = "ticket"
    elif role == "PM":
        mode = "orchestrator"
    else:
        mode = "project"
    try:
        code = code_host_for(project)
    except CodeHostError:
        code = None
    no_shell = mode == "orchestrator" or role in NO_SHELL_ROLES
    ctx = TurnContext(
        jira=jira,
        jira_key=jira.key if jira else "",
        server=None if no_shell else server,
        enabled_mcps=enabled_mcps,
        author=f"{agent_cfg['display_name']} (for {sender['name']})",
        role=role,
        mode=mode,
        code=code,
        issue_key=issue.key if issue else "",
        git_env=git_env(project, agent_cfg["display_name"]),
        deploy=deploy_config(project),
        human_request=human_request,
        project_id=project_id,
        thread_key=thread_key,
        asked_msg_id=skip_msg_id,
        target_url=project.get("target_url") or "",
        scope=json.loads(project.get("scope_json") or "[]"),
    )
    if mode == "orchestrator":
        async def delegate(to_role: str, key: str, task: str) -> tuple[bool, str, str]:
            return await _delegate(project, sender, agent_cfg, to_role, key, task)

        ctx.delegate = delegate

    # Work arriving at a role moves the ticket to the status the project maps to that role, before the agent starts,
    # so whatever the agent then does to the ticket stands.
    arrival: list[ToolCallRecord] = []
    target = json.loads(project["jira_status_map_json"] or "{}").get(role) if issue and via_handoff else None
    if issue and jira and target and _should_move(jira.mode, issue, target):
        ok, summary, output = await _execute_tool("jira_transition", {"key": issue.key, "status": target}, ctx)
        arrival.append(ToolCallRecord(tool="jira_transition", summary=summary, output=output, ok=ok))
        try:
            issue = await jira.get(issue.key)
        except JiraError:
            pass

    reply_text, tool_calls, llm_mode = await run_agent_turn(
        project=project, issue=issue, history=history, user_message=message, agent_cfg=agent_cfg, ctx=ctx
    )
    tool_calls = arrival + tool_calls
    if issue and jira:
        try:
            issue = await jira.get(issue.key)
        except JiraError:
            pass

    with get_conn() as conn:
        agent_msg = _insert_msg(conn, project_id, thread_key, "agent", agent_cfg["display_name"], role, reply_text,
                                [tc.model_dump() for tc in tool_calls], ctx.server["id"] if ctx.server else None,
                                thinking=ctx.thinking)
        _set_thread(conn, project_id, thread_key, active_role=role)
        notes: list[dict[str, Any]] = []
        for ev in ctx.events:
            if ev["type"] == "mr_review" and ev["verdict"] == "approve":
                maintainers = ", ".join(r[0] for r in conn.execute(
                    "SELECT name FROM members WHERE project_id = ? AND is_maintainer = 1", (project_id,)).fetchall())
                notes.append(_insert_msg(
                    conn, project_id, thread_key, "system", "Platform", role,
                    f"{agent_cfg['display_name']} approved MR !{ev['iid']}. Waiting for a maintainer "
                    f"({maintainers or 'none set'}) to merge it; QA starts after the merge."))
    return TurnResult(agent_msg, ctx, role, agent_cfg["display_name"], ctx.server, issue, llm_mode, notes)


ORCHESTRATOR_CFG = {"role": ORCHESTRATOR, "display_name": "Orchestrator", "system_prompt": "", "model": "",
                    "member_id": None, "default_server_id": None}


async def _orchestrator_turn(project: dict[str, Any], thread_key: str, message: str, sender: dict[str, Any],
                             skip_msg_id: str | None) -> TurnResult:
    """One turn of a ticket's orchestrator (services/orchestrator.py runs it): delegates, then waits or finishes."""
    project_id = project["id"]
    agent_cfg = dict(ORCHESTRATOR_CFG)
    with get_conn() as conn:
        agents = [r[0] for r in conn.execute(
            "SELECT DISTINCT role FROM agent_configs WHERE project_id = ? ORDER BY role", (project_id,)).fetchall()]
        # Jira through the same MCP the agents use (the ticket's comments); no other MCP.
        jira_mcps = {m["id"]: m for role in agents for m in project_setup.mcps_for_role(conn, project_id, role)
                     if mcp_slug(m) == "jira"}
        history = [_row_to_msg(r) for r in conn.execute(
            "SELECT * FROM thread_messages WHERE project_id = ? AND thread_key = ? ORDER BY created_at ASC",
            (project_id, thread_key)).fetchall() if r["id"] != skip_msg_id]
    jira = jira_for(project)
    try:
        issue = await jira.get(thread_key)
    except JiraError as exc:
        raise _jira_http_error(exc) from exc
    try:
        code = code_host_for(project)
    except CodeHostError:
        code = None
    ctx = TurnContext(
        jira=jira, jira_key=jira.key, server=None, enabled_mcps=list(jira_mcps.values())[:1],
        author=f"Orchestrator (for {sender['name']})", role=ORCHESTRATOR, mode="conductor", code=code,
        issue_key=issue.key, deploy=deploy_config(project), project_id=project_id, thread_key=thread_key,
        asked_msg_id=skip_msg_id, agents=agents,
    )

    async def delegate(to_role: str, key: str, task: str) -> tuple[bool, str, str]:
        return await _delegate(project, sender, agent_cfg, to_role, key, task)

    ctx.delegate = delegate
    reply_text, tool_calls, llm_mode = await run_agent_turn(
        project=project, issue=issue, history=history, user_message=message, agent_cfg=agent_cfg, ctx=ctx)
    with get_conn() as conn:
        agent_msg = _insert_msg(conn, project_id, thread_key, "agent", agent_cfg["display_name"], ORCHESTRATOR,
                                reply_text, [tc.model_dump() for tc in tool_calls], thinking=ctx.thinking)
        _set_thread(conn, project_id, thread_key, active_role=ORCHESTRATOR)
    return TurnResult(agent_msg, ctx, ORCHESTRATOR, agent_cfg["display_name"], None, issue, llm_mode, [])


async def _run_chain(project: dict[str, Any], thread_key: str, sender: dict[str, Any], role: str, message: str, *,
                     requested_server_id: str | None, via_handoff: bool, skip_msg_id: str | None,
                     human_request: str = "") -> tuple[list[dict[str, Any]], TurnResult]:
    """Run an agent turn, then follow its handoffs while they are safe to start without a human."""
    out: list[dict[str, Any]] = []
    for step in range(MAX_CHAIN):
        res = await _agent_turn(project, thread_key, role, message, sender, requested_server_id=requested_server_id,
                                via_handoff=via_handoff, skip_msg_id=skip_msg_id,
                                human_request=human_request if step == 0 else "")
        out += [res.agent_msg, *res.notes]
        h = res.ctx.handoff
        if not h:
            break
        nxt = _server_for_handoff(project["id"], h["role"])
        gated = needs_approval(h["role"], nxt)
        if gated or step == MAX_CHAIN - 1:
            reason = (
                f"{h['role']} work on {(nxt or {}).get('name', 'its server')} needs a human to approve it"
                if gated
                else f"stopped after {MAX_CHAIN} automatic handoffs in one go"
            )
            pending = {"role": h["role"], "summary": h["summary"], "from_role": res.role,
                       "from_name": res.agent_name, "reason": reason}
            with get_conn() as conn:
                _set_thread(conn, project["id"], thread_key, pending=pending)
                out.append(_insert_msg(conn, project["id"], thread_key, "system", "Platform", res.role,
                                       f"{res.agent_name} asks to hand off to {h['role']}. Waiting for approval: {reason}."))
            break
        with get_conn() as conn:
            note = _insert_msg(conn, project["id"], thread_key, "system", "Platform", res.role,
                               f"{res.agent_name} handed off to {h['role']}: {h['summary']}")
        out.append(note)
        role, via_handoff, requested_server_id, skip_msg_id = h["role"], True, None, note["id"]
        message = f"Handoff from {res.agent_name} ({res.role}):\n{h['summary']}"
    return out, res


async def _delegate(project: dict[str, Any], sender: dict[str, Any], coordinator: dict[str, Any],
                    role: str, key: str, task: str) -> tuple[bool, str, str]:
    """The coordinator's `delegate` tool: run `role` on ticket `key`, in that ticket's thread."""
    try:
        await jira_for(project).get(key)
    except JiraError as exc:
        return False, f"Cannot delegate {key}", str(exc)
    who = coordinator["display_name"]
    by = coordinator["role"]
    server = _server_for_handoff(project["id"], role)
    if needs_approval(role, server):
        pending = {"role": role, "summary": task, "from_role": by, "from_name": who,
                   "reason": f"{role} work on {(server or {}).get('name', 'its server')} needs a human to approve it"}
        with get_conn() as conn:
            _insert_msg(conn, project["id"], key, "system", "Platform", by,
                        f"{who} wants {role} to work on this ticket. Waiting for approval:\n{task}")
            _set_thread(conn, project["id"], key, pending=pending, new_thread_role=by)
        return True, f"Delegate {key} → {role}: waiting for approval", (
            f"Not started: {role} work needs a human to approve it in the {key} thread."
        )
    with get_conn() as conn:
        where = "" if by == ORCHESTRATOR else " from the project thread"
        note = _insert_msg(conn, project["id"], key, "system", "Platform", by,
                           f"{who} delegated this ticket to {role}{where}:\n{task}")
    try:
        res = await _agent_turn(project, key, role, f"Task from {who} (coordinator):\n{task}", sender,
                                requested_server_id=None, via_handoff=True, skip_msg_id=note["id"])
    except HTTPException as exc:
        return False, f"Delegate {key} → {role} failed", str(exc.detail)
    except Exception as exc:  # the agent's own LLM call failed; report it to the coordinator instead of crashing
        return False, f"Delegate {key} → {role} failed", f"{type(exc).__name__}: {exc}"
    report = res.agent_msg["content"]
    if res.ctx.handoff and by == ORCHESTRATOR:  # the orchestrator decides what comes next
        h = res.ctx.handoff
        report += f"\n(It suggests handing the ticket to {h['role']}: {h['summary'][:800]})"
    elif res.ctx.handoff:
        h = res.ctx.handoff
        # A delegated agent's handoff is never chained automatically: it waits for a human in the ticket thread.
        pending = {"role": h["role"], "summary": h["summary"], "from_role": role, "from_name": res.agent_name,
                   "reason": "handoffs inside a delegated task wait for a human"}
        with get_conn() as conn:
            _set_thread(conn, project["id"], key, pending=pending)
            _insert_msg(conn, project["id"], key, "system", "Platform", role,
                        f"{res.agent_name} asks to hand off to {h['role']}. Waiting for approval: {pending['reason']}.")
        report += f"\n(It asks to hand off to {h['role']}; waiting for human approval in {key}.)"
    return True, f"Delegated {key} → {role}", report[:3000]


async def on_merged(project: dict[str, Any], mr: MergeRequest, by: str) -> None:
    """An MR was merged: note it in the ticket's thread and Jira, and queue QA on the TEST server for approval."""
    key = mr.issue_key
    if not key:
        return
    cfg = deploy_config(project)
    sha = ""
    ci_note = ""
    if cfg:
        try:
            sha = (await code_host_for(project).branch_sha(mr.target_branch) or "")[:7]
        except CodeHostError:
            sha = ""
        ok, detail = await trigger_ci(project, sha) if sha else (False, "merge commit not found")
        targets = ", ".join(f"{e['name']} ({e['url']})" for e in auto_envs(cfg)) or "no environment"
        qa = qa_env(cfg) or {"name": "dev", "url": ""}
        who = detail if cfg.get("ci") == "builtin" else f"Jenkins ({cfg['ci_job']})"
        ci_note = (f" {who} is testing and building {sha} and will deploy it to {targets} "
                   f"through {rollout_by(cfg)}." if ok else f" CI could not start: {detail}.")
        summary = (f"MR !{mr.iid} ({mr.source_branch}) was merged into {mr.target_branch} by {by} as commit {sha}. "
                   f"CI deploys it to {qa['name']} ({qa['url']}); verify the ticket's acceptance criteria "
                   f"there once {qa['name']} runs that version.")
        where = f"on {qa['name']}"
    else:
        summary = (f"MR !{mr.iid} ({mr.source_branch}) was merged into {mr.target_branch} by {by}. "
                   f"Update the TEST server's checkout (git checkout {mr.target_branch} && git pull) and verify "
                   "the ticket's acceptance criteria there.")
        where = "on the TEST server"
    if orchestrator.state(project["id"], key) in orchestrator.ACTIVE:  # it hears of the merge and decides on QA
        with get_conn() as conn:
            _insert_msg(conn, project["id"], key, "system", "Platform", "REVIEWER",
                        f"{by} merged MR !{mr.iid} into {mr.target_branch}.{ci_note}")
        try:
            await jira_for(project).comment(key, f"MR !{mr.iid} merged into {mr.target_branch} by {by}.", author="Jarvis")
        except JiraError:
            pass
        return
    pending = {"role": "TESTER", "summary": summary, "from_role": "REVIEWER", "from_name": by,
               "reason": "QA starts when a human confirms the merged build should be tested"}
    with get_conn() as conn:
        _insert_msg(conn, project["id"], key, "system", "Platform", "REVIEWER",
                    f"{by} merged MR !{mr.iid} into {mr.target_branch}.{ci_note} Approve to start QA {where}.")
        _set_thread(conn, project["id"], key, pending=pending, new_thread_role="REVIEWER")
    try:
        await jira_for(project).comment(key, f"MR !{mr.iid} merged into {mr.target_branch} by {by}.", author="Jarvis")
    except JiraError:
        pass


def _response(project_id: str, thread_key: str, messages: list[dict[str, Any]], res: TurnResult | None) -> ThreadChatResponse:
    if res is None:
        with get_conn() as conn:
            row = conn.execute("SELECT active_role FROM threads WHERE project_id = ? AND thread_key = ?",
                               (project_id, thread_key)).fetchone()
        active = row[0] if row else "PO"
    return ThreadChatResponse(
        messages=messages,
        switched_server_id=res.server["id"] if res and res.server else None,
        active_role=res.role if res else active,
        issue=res.issue.to_dict() if res and res.issue else None,
        pending_handoff=_pending(project_id, thread_key),
        llm_mode=res.llm_mode if res else "none",
    )


@router.post("/threads/{thread_key}/chat", response_model=ThreadChatResponse)
async def chat_in_thread(project_id: str, thread_key: str, body: ThreadChatRequest):
    thread_key = _key(thread_key)
    with get_conn() as conn:
        project = _project(conn, project_id)
        sender = _sender(conn, project_id, body.sender_member_id)
    # The project thread is the coordinator's (PM) unless a role is tagged; a ticket thread is the sender's own agent's.
    default_role = "PM" if thread_key == PROJECT_THREAD else sender["role"]
    role, mentioned = detect_target_role(body.message, default_role)
    orch = orchestrator.state(project_id, thread_key) if thread_key != PROJECT_THREAD else ""
    if orch == "running":
        raise HTTPException(status_code=409, detail="The orchestrator is working on this ticket. Wait for its turn "
                                                    "to end, or Stop it.")
    if orch == "waiting" and not mentioned:  # an answer (or a new instruction) for the orchestrator
        with get_conn() as conn:
            user_msg = _insert_msg(conn, project_id, thread_key, "human", sender["name"], sender["role"], body.message)
        orchestrator.wake_for_human(project_id, thread_key, user_msg)
        return _response(project_id, thread_key, [user_msg], None)
    if not mentioned and thread_key != PROJECT_THREAD:
        with get_conn() as conn:
            has_agent = conn.execute("SELECT 1 FROM agent_configs WHERE project_id = ? AND role = ?",
                                     (project_id, role)).fetchone()
        if not has_agent:
            raise HTTPException(status_code=400, detail=f"{sender['name']} ({sender['role']}) has no agent of their "
                                                        f"own here: tag the agent to ask, e.g. @ba or @dev.")

    with get_conn() as conn:
        user_msg = _insert_msg(conn, project_id, thread_key, "human", sender["name"], sender["role"], body.message,
                               server_id=body.target_server_id)
        pending = _pending(project_id, thread_key)
        if pending and mentioned and pending["role"] == role:
            _set_thread(conn, project_id, thread_key, pending=None)  # tagging the role is the approval

    msgs, res = await _run_chain(project, thread_key, sender, role, body.message,
                                 requested_server_id=body.target_server_id, via_handoff=mentioned,
                                 skip_msg_id=user_msg["id"], human_request=body.message)
    return _response(project_id, thread_key, [user_msg, *msgs], res)


@router.post("/threads/{thread_key}/handoff/approve", response_model=ThreadChatResponse)
async def approve_handoff(project_id: str, thread_key: str, body: HandoffDecision):
    thread_key = _key(thread_key)
    with get_conn() as conn:
        project = _project(conn, project_id)
        sender = _sender(conn, project_id, body.sender_member_id)
    pending = _pending(project_id, thread_key)
    if not pending:
        raise HTTPException(status_code=404, detail="Nothing is waiting for approval in this thread")
    with get_conn() as conn:
        _set_thread(conn, project_id, thread_key, pending=None)
        note = _insert_msg(conn, project_id, thread_key, "system", "Platform", sender["role"],
                           f"{sender['name']} approved the handoff to {pending['role']}.")
    message = (f"Handoff from {pending['from_name']} ({pending['from_role']}), approved by {sender['name']}:\n"
               f"{pending['summary']}")
    msgs, res = await _run_chain(project, thread_key, sender, pending["role"], message,
                                 requested_server_id=None, via_handoff=True, skip_msg_id=note["id"])
    return _response(project_id, thread_key, [note, *msgs], res)


@router.post("/threads/{thread_key}/handoff/dismiss", response_model=ThreadChatResponse)
def dismiss_handoff(project_id: str, thread_key: str, body: HandoffDecision):
    thread_key = _key(thread_key)
    with get_conn() as conn:
        _project(conn, project_id)
        sender = _sender(conn, project_id, body.sender_member_id)
    pending = _pending(project_id, thread_key)
    if not pending:
        raise HTTPException(status_code=404, detail="Nothing is waiting for approval in this thread")
    with get_conn() as conn:
        _set_thread(conn, project_id, thread_key, pending=None)
        note = _insert_msg(conn, project_id, thread_key, "system", "Platform", sender["role"],
                           f"{sender['name']} dismissed the handoff to {pending['role']}.")
    return _response(project_id, thread_key, [note], None)
