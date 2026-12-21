"""Git over HTTP for the projects' local repositories (data/remotes/<project>.git), for workspace sandboxes.

A sandbox runs in the cluster and cannot reach the repository's path on this machine, so it clones and pushes
here. This is `git http-backend` (git's own smart-HTTP server) behind Basic auth:

- user = member id, password = that member's sandbox git token (only its SHA-256 is stored, table git_tokens);
- a token is good for its own project only;
- the repository's pre-receive hook still protects main: JARVIS_ALLOW_PROTECTED never reaches git from here,
  so a push to main is refused and only the platform's merge (as the maintainer) writes main.

Run it as its own process, bound to the address the cluster reaches (the minikube network's gateway), e.g.
    uvicorn app.git_http:app --host 192.168.67.1 --port 8100
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import re
import secrets
import sqlite3
from typing import Any, AsyncIterator

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route

from app.config import settings
from app.services.code_host import remotes_dir

REPO_RE = re.compile(r"^/(?P<project>[A-Za-z0-9_.-]+)\.git(?P<rest>/.*)?$")
ALLOWED_REST = re.compile(r"^/(info/refs|git-upload-pack|git-receive-pack|HEAD|objects/.+)$")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


def _member_for(project_id: str, member_id: str, token: str) -> dict[str, Any] | None:
    conn = sqlite3.connect(settings.db_file)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            """SELECT m.id, m.name FROM git_tokens t JOIN members m ON m.id = t.member_id
               WHERE t.project_id = ? AND t.member_id = ? AND t.token_hash = ? AND m.project_id = ?""",
            (project_id, member_id, hash_token(token), project_id),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def _unauthorized() -> Response:
    return PlainTextResponse("Authentication required", status_code=401,
                             headers={"WWW-Authenticate": 'Basic realm="jarvis-git"'})


def _credentials(request: Request) -> tuple[str, str] | None:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("basic "):
        return None
    try:
        user, _, password = base64.b64decode(auth[6:]).decode().partition(":")
    except (ValueError, UnicodeDecodeError):
        return None
    return (user, password) if user and password else None


async def git(request: Request) -> Response:
    m = REPO_RE.match(request.url.path)
    rest = (m.group("rest") or "") if m else ""
    if not m or not ALLOWED_REST.match(rest):
        return PlainTextResponse("Not found", status_code=404)
    project_id = m.group("project")
    if not (remotes_dir() / f"{project_id}.git").is_dir():
        return PlainTextResponse("Not found", status_code=404)

    creds = _credentials(request)
    member = _member_for(project_id, *creds) if creds else None
    if not member:  # reads need a token too: the code is not public
        return _unauthorized()

    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(remotes_dir()),
        "GIT_PROJECT_ROOT": str(remotes_dir()),
        "GIT_HTTP_EXPORT_ALL": "1",
        "PATH_INFO": f"/{project_id}.git{rest}",
        "REQUEST_METHOD": request.method,
        "QUERY_STRING": request.url.query,
        "CONTENT_TYPE": request.headers.get("content-type", ""),
        "REMOTE_USER": member["name"],
        "REMOTE_ADDR": request.client.host if request.client else "",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    for header, var in (("content-encoding", "HTTP_CONTENT_ENCODING"), ("git-protocol", "GIT_PROTOCOL")):
        if request.headers.get(header):
            env[var] = request.headers[header]
    if request.headers.get("content-length"):
        env["CONTENT_LENGTH"] = request.headers["content-length"]

    proc = await asyncio.create_subprocess_exec(
        "git", "http-backend", env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )

    async def feed() -> None:
        assert proc.stdin
        try:
            async for chunk in request.stream():  # chunked bodies arrive de-chunked; EOF ends the request
                proc.stdin.write(chunk)
                await proc.stdin.drain()
        finally:
            proc.stdin.close()

    feeder = asyncio.create_task(feed())
    assert proc.stdout
    status, headers = 200, {}
    while True:  # CGI headers
        line = (await proc.stdout.readline()).decode("latin-1").rstrip("\r\n")
        if not line:
            break
        key, _, value = line.partition(":")
        if key.lower() == "status":
            status = int(value.strip().split()[0])
        else:
            headers[key.strip()] = value.strip()

    async def body() -> AsyncIterator[bytes]:
        assert proc.stdout
        while chunk := await proc.stdout.read(65536):
            yield chunk
        await feeder
        await proc.wait()

    return StreamingResponse(body(), status_code=status, headers=headers)


app = Starlette(routes=[Route("/{path:path}", git, methods=["GET", "POST"])])
