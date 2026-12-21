from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.db import get_conn, new_id
from app.models import (
    ExecCommandRequest,
    ExecCommandResult,
    FileReadRequest,
    FileWriteRequest,
    PreviewRequest,
    ServerCreate,
    ServerOut,
    ServerUpdate,
)
from app.services.executor import (
    list_server_files,
    read_server_file,
    run_command_on_server,
    write_server_file,
)

router = APIRouter(prefix="/api/servers", tags=["servers"])


def _row_to_server(row) -> dict:
    d = dict(row)
    d["read_only"] = bool(d["read_only"])
    return d


@router.get("", response_model=list[ServerOut])
def list_servers(project_id: str):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM servers WHERE project_id = ? ORDER BY scope DESC, id ASC",
            (project_id,),
        ).fetchall()
        return [_row_to_server(r) for r in rows]


@router.post("", response_model=ServerOut)
def create_server(body: ServerCreate):
    sid = new_id("srv")
    if body.exec_mode == "sandbox":
        # A sandbox is one member's workspace in the cluster: it clones with that member's
        # git token, so it needs an owner, and its "host" is the Sandbox object's name.
        if body.scope != "personal" or not body.owner_member_id:
            raise HTTPException(status_code=400, detail="A sandbox server is a personal workspace: give its owner")
        from app.services.sandbox import sandbox_name

        body.host = sandbox_name({"id": sid})
        body.username = "sandbox"
        body.port = 0
        if not body.work_dir.startswith("/workspace/"):
            body.work_dir = "/workspace/repo"
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO servers (
                id, project_id, name, scope, env_tier, owner_member_id,
                exec_mode, host, port, username, ssh_key_path, docker_container,
                work_dir, runtime_stack, read_only, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                sid,
                body.project_id,
                body.name,
                body.scope,
                body.env_tier,
                body.owner_member_id,
                body.exec_mode,
                body.host,
                body.port,
                body.username,
                body.ssh_key_path,
                body.docker_container,
                body.work_dir,
                body.runtime_stack,
                1 if body.read_only else 0,
                "online" if body.exec_mode == "local" else "configured",
            ),
        )
        row = conn.execute("SELECT * FROM servers WHERE id = ?", (sid,)).fetchone()
        return _row_to_server(row)


@router.patch("/{server_id}", response_model=ServerOut)
def update_server(server_id: str, body: ServerUpdate):
    updates = body.model_dump(exclude_none=True)
    if "read_only" in updates:
        updates["read_only"] = 1 if updates["read_only"] else 0
    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")

    set_clause = ", ".join(f"{k} = ?" for k in updates)
    vals = list(updates.values()) + [server_id]
    with get_conn() as conn:
        cur = conn.execute(f"UPDATE servers SET {set_clause} WHERE id = ?", vals)
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Server not found")
        row = conn.execute("SELECT * FROM servers WHERE id = ?", (server_id,)).fetchone()
        return _row_to_server(row)


@router.delete("/{server_id}")
async def delete_server(server_id: str):
    server = _get_server_or_404(server_id)
    note = ""
    if server["exec_mode"] == "sandbox":
        # Stop the VM but keep the Sandbox and its volume: the member's files are not ours to drop.
        from app.services import sandbox

        try:
            if await sandbox.state(server) not in ("missing",):
                await sandbox.suspend(server)
                note = f"sandbox {sandbox.sandbox_name(server)} suspended; its volume is kept"
        except sandbox.SandboxError as exc:
            note = f"sandbox left as it was: {exc}"
    with get_conn() as conn:
        conn.execute("DELETE FROM servers WHERE id = ?", (server_id,))
    return {"deleted": True, "id": server_id, "note": note}


def _get_server_or_404(server_id: str) -> dict:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM servers WHERE id = ?", (server_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Server not found")
        return _row_to_server(row)


@router.post("/{server_id}/exec", response_model=ExecCommandResult)
async def exec_command(server_id: str, body: ExecCommandRequest):
    srv = _get_server_or_404(server_id)
    res = await run_command_on_server(srv, body.command, timeout_seconds=body.timeout_seconds)
    # Update live status
    new_status = "guarded" if srv["read_only"] else ("online" if res.exit_code == 0 else "unreachable")
    with get_conn() as conn:
        conn.execute("UPDATE servers SET status = ? WHERE id = ?", (new_status, server_id))
    return res


@router.post("/{server_id}/test", response_model=ExecCommandResult)
async def test_connection(server_id: str):
    srv = _get_server_or_404(server_id)
    res = await run_command_on_server(srv, "echo OK && hostname && uname -s", timeout_seconds=10)
    new_status = "guarded" if (srv["read_only"] and res.exit_code == 0) else ("online" if res.exit_code == 0 else "unreachable")
    with get_conn() as conn:
        conn.execute("UPDATE servers SET status = ? WHERE id = ?", (new_status, server_id))
    return res


@router.get("/{server_id}/files")
async def get_files(server_id: str, subpath: str = "."):
    srv = _get_server_or_404(server_id)
    files = await list_server_files(srv, subpath=subpath)
    return {"server_id": server_id, "files": files}


@router.post("/{server_id}/files/read")
async def read_file(server_id: str, body: FileReadRequest):
    srv = _get_server_or_404(server_id)
    ok, content = await read_server_file(srv, body.path)
    if not ok:
        raise HTTPException(status_code=400, detail=content)
    return {"path": body.path, "content": content}


@router.post("/{server_id}/files/write")
async def write_file(server_id: str, body: FileWriteRequest):
    srv = _get_server_or_404(server_id)
    ok, msg = await write_server_file(srv, body.path, body.content)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


@router.get("/{server_id}/ports")
async def listening_ports(server_id: str):
    """TCP ports something listens on inside a sandbox workspace, for the Preview menu."""
    import json

    from app.services import preview

    server = _get_server_or_404(server_id)
    if server["exec_mode"] != "sandbox":
        raise HTTPException(status_code=400, detail="Previews are for sandbox workspaces")
    res = await run_command_on_server(server, preview.PORTS_SCRIPT, timeout_seconds=20)
    if res.exit_code != 0:
        raise HTTPException(status_code=502, detail=(res.stderr or res.stdout).strip()[-300:])
    try:
        ports = json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise HTTPException(status_code=502, detail="Could not read the sandbox's ports") from exc
    return {"ports": [p for p in ports if p["port"] != preview.RUNTIME_PORT]}


@router.post("/{server_id}/preview")
def open_preview(server_id: str, body: PreviewRequest):
    """A one-minute link that opens <port> of this sandbox in the browser, as the asking member."""
    from app.services import preview

    server = _get_server_or_404(server_id)
    try:
        url = preview.ticket_url(server, body.port, body.sender_member_id)
    except preview.PreviewError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"url": url, "origin": preview.origin(server, body.port)}
