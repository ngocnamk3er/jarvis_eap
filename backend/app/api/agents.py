from __future__ import annotations

import base64
import json
from fastapi import APIRouter, HTTPException

from app.db import PLAYWRIGHT_BLOCKED_TOOLS, get_conn, new_id
from app.models import (
    AgentConfigOut,
    AgentConfigUpdate,
    McpServerCreate,
    McpServerOut,
    McpServerUpdate,
)
from app.services.mcp_client import discover_mcp_tools

router = APIRouter(prefix="/api", tags=["agents-and-mcps"])


def _row_to_mcp(row) -> dict:
    return {
        "id": row["id"],
        "member_id": row["member_id"],
        "name": row["name"],
        "category": row["category"],
        "transport": row["transport"],
        "url": row["url"],
        "description": row["description"],
        "enabled": bool(row["enabled"]),
        "headers": {k: HEADER_MASK for k in json.loads(row["headers_json"] or "{}")},
        "discovered_tools": json.loads(row["discovered_tools_json"] or "[]"),
        "allowed_tools": json.loads(row["allowed_tools_json"] or "[]"),
    }


HEADER_MASK = "••••••••"


def _merge_headers(stored: dict[str, str], sent: dict[str, str]) -> dict[str, str]:
    """Headers from the browser: a masked value keeps the stored one, a missing header is removed."""
    return {k: stored.get(k, "") if v == HEADER_MASK else v for k, v in sent.items() if v}


@router.get("/agents", response_model=list[AgentConfigOut])
def list_agents(project_id: str):
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM agent_configs WHERE project_id = ? ORDER BY id ASC", (project_id,)).fetchall()
        return [dict(r) for r in rows]


@router.patch("/agents/{agent_id}", response_model=AgentConfigOut)
def update_agent(agent_id: str, body: AgentConfigUpdate):
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    vals = list(updates.values()) + [agent_id]
    with get_conn() as conn:
        cur = conn.execute(f"UPDATE agent_configs SET {set_clause} WHERE id = ?", vals)
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Agent config not found")
        row = conn.execute("SELECT * FROM agent_configs WHERE id = ?", (agent_id,)).fetchone()
        return dict(row)


def _refuse_if_fixed(conn, *, member_id: str = "", mcp_id: str = "") -> None:
    """A project made from a template keeps the tools it was created with (Project tools); its members do not add,
    remove or repoint MCP servers of their own."""
    row = conn.execute(
        "SELECT p.template FROM projects p JOIN members m ON m.project_id = p.id "
        "LEFT JOIN mcp_servers s ON s.member_id = m.id WHERE m.id = ? OR s.id = ? LIMIT 1",
        (member_id, mcp_id)).fetchone()
    if row and row[0]:
        raise HTTPException(status_code=409, detail="The tools were fixed when this project was created from its "
                                                    "template: MCP servers cannot be added, removed or changed")


@router.get("/mcps", response_model=list[McpServerOut])
def list_mcps(member_id: str):
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM mcp_servers WHERE member_id = ? ORDER BY id ASC", (member_id,)).fetchall()
        return [_row_to_mcp(r) for r in rows]


@router.post("/mcps", response_model=McpServerOut)
def create_mcp(body: McpServerCreate):
    mid = new_id("mcp")
    with get_conn() as conn:
        _refuse_if_fixed(conn, member_id=body.member_id)
        conn.execute(
            """INSERT INTO mcp_servers (
                id, member_id, name, category, transport, url, description, enabled, headers_json, discovered_tools_json,
                allowed_tools_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', ?)""",
            (
                mid,
                body.member_id,
                body.name,
                body.category,
                body.transport,
                body.url,
                body.description,
                1 if body.enabled else 0,
                json.dumps(body.headers),
                json.dumps(body.allowed_tools),
            ),
        )
        row = conn.execute("SELECT * FROM mcp_servers WHERE id = ?", (mid,)).fetchone()
        return _row_to_mcp(row)


@router.patch("/mcps/{mcp_id}", response_model=McpServerOut)
def update_mcp(mcp_id: str, body: McpServerUpdate):
    with get_conn() as conn:
        _refuse_if_fixed(conn, mcp_id=mcp_id)
    updates: dict = {}
    if body.name is not None:
        updates["name"] = body.name
    if body.url is not None:
        updates["url"] = body.url
    if body.description is not None:
        updates["description"] = body.description
    if body.enabled is not None:
        updates["enabled"] = 1 if body.enabled else 0
    if body.headers is not None or body.auth is not None or body.allowed_tools is not None:
        with get_conn() as conn:
            row = conn.execute("SELECT headers_json FROM mcp_servers WHERE id = ?", (mcp_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="MCP server not found")
        headers = json.loads(row[0] or "{}")
        if body.headers is not None:
            headers = _merge_headers(headers, body.headers)
        if body.auth is not None:
            headers.pop("Authorization", None)
            for k in [k for k in headers if k.startswith("?")]:
                headers.pop(k)
            if body.auth.type == "query":
                if not body.auth.param.strip():
                    raise HTTPException(status_code=422, detail="auth.param is required for query auth")
                headers["?" + body.auth.param.strip()] = body.auth.token
            elif body.auth.type == "basic":
                cred = base64.b64encode(f"{body.auth.username}:{body.auth.token}".encode()).decode()
                headers["Authorization"] = f"Basic {cred}"
            elif body.auth.type == "bearer":
                headers["Authorization"] = f"Bearer {body.auth.token}"
        updates["headers_json"] = json.dumps(headers)
        if body.allowed_tools is not None:
            updates["allowed_tools_json"] = json.dumps(body.allowed_tools)
    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")

    set_clause = ", ".join(f"{k} = ?" for k in updates)
    vals = list(updates.values()) + [mcp_id]
    with get_conn() as conn:
        cur = conn.execute(f"UPDATE mcp_servers SET {set_clause} WHERE id = ?", vals)
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="MCP server not found")
        row = conn.execute("SELECT * FROM mcp_servers WHERE id = ?", (mcp_id,)).fetchone()
        return _row_to_mcp(row)


@router.delete("/mcps/{mcp_id}")
def delete_mcp(mcp_id: str):
    with get_conn() as conn:
        _refuse_if_fixed(conn, mcp_id=mcp_id)
        cur = conn.execute("DELETE FROM mcp_servers WHERE id = ?", (mcp_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="MCP server not found")
    return {"deleted": True, "id": mcp_id}


@router.post("/mcps/{mcp_id}/discover")
async def discover_mcp(mcp_id: str):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM mcp_servers WHERE id = ?", (mcp_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="MCP server not found")
        mcp = _row_to_mcp(row)
        raw_headers = json.loads(row["headers_json"] or "{}")  # mcp["headers"] is masked

    ok, tools, detail = await discover_mcp_tools(mcp["url"], raw_headers)
    names = [t["name"] for t in tools]
    if ok:
        with get_conn() as conn:
            conn.execute(
                "UPDATE mcp_servers SET discovered_tools_json = ?, tool_schemas_json = ? WHERE id = ?",
                (json.dumps(names), json.dumps(tools), mcp_id),
            )
            # a Playwright MCP, wherever it runs: its tools that reach the host are not handed to agents
            if set(names) & set(PLAYWRIGHT_BLOCKED_TOOLS) and not mcp["allowed_tools"]:
                allowed = [n for n in names if n not in PLAYWRIGHT_BLOCKED_TOOLS]
                conn.execute("UPDATE mcp_servers SET allowed_tools_json = ? WHERE id = ?", (json.dumps(allowed), mcp_id))
    return {"ok": ok, "tools": names if ok else mcp["discovered_tools"], "detail": detail}
