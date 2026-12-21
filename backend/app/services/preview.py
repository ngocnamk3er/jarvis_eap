"""Previews: open a web server that runs inside a member's workspace sandbox (a front-end dev server, an API,
Storybook, a test report) in the browser.

Each preview has its own origin, `http://<port>--<sandbox>.<preview_domain>:<preview_port>` (e.g.
http://5173--srv-u-nam.localhost:8102), served by the preview proxy (`app.preview`). Its own origin means the app
runs at `/` exactly as on localhost (no base path), its cookies and storage stay its own, and its scripts cannot
read Jarvis's pages.

Who may open it: any member of the server's project (a reviewer or tester looks at a developer's work). The
platform API hands out a ticket (HMAC-signed, 60 s); the proxy trades it for a session cookie on that origin only.
Port 8888 is never served: it is the sandbox runtime's own command API.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any

from app.config import settings
from app.db import get_conn

TICKET_PARAM = "__jarvis_preview"
COOKIE = "jarvis_preview"
TICKET_SECONDS = 60
SESSION_SECONDS = 8 * 3600
RUNTIME_PORT = 8888  # the sandbox runtime's /execute API: never exposed through a preview
LABEL_RE = re.compile(r"^(?P<port>\d{2,5})--(?P<name>[a-z0-9]([a-z0-9-]*[a-z0-9])?)$")

# Lists listening TCP sockets from /proc (no tools needed in the image): [{"port": 5173, "loopback": false}, ...]
PORTS_SCRIPT = r"""python3 - <<'PY'
import json
LOOP = {"0100007F", "00000000000000000000000001000000", "0000000000000000FFFF00000100007F"}
seen = {}
for path in ("/proc/net/tcp", "/proc/net/tcp6"):
    try:
        rows = open(path).read().splitlines()[1:]
    except OSError:
        continue
    for row in rows:
        f = row.split()
        if len(f) < 4 or f[3] != "0A":
            continue
        addr, port = f[1].split(":")
        port = int(port, 16)
        seen[port] = seen.get(port, True) and addr in LOOP
print(json.dumps([{"port": p, "loopback": lo} for p, lo in sorted(seen.items())]))
PY"""


class PreviewError(Exception):
    pass


def _key() -> bytes:
    """The signing key, made once and kept next to the database (mode 600)."""
    path = Path(settings.database_path).resolve().parent / "preview.key"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(secrets.token_hex(32))
    return path.read_text().strip().encode()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign(kind: str, server_id: str, port: int, member_id: str, seconds: int) -> str:
    body = _b64(json.dumps({"k": kind, "s": server_id, "p": port, "m": member_id,
                            "e": int(time.time()) + seconds}, separators=(",", ":")).encode())
    mac = hmac.new(_key(), body.encode(), hashlib.sha256).digest()
    return f"{body}.{_b64(mac)}"


def verify(token: str, kind: str, server_id: str, port: int) -> str | None:
    """The member id the token was made for, if it is genuine, unexpired, and for this kind/server/port."""
    try:
        body, mac = token.split(".", 1)
        if not hmac.compare_digest(_unb64(mac), hmac.new(_key(), body.encode(), hashlib.sha256).digest()):
            return None
        data = json.loads(_unb64(body))
    except (ValueError, TypeError):
        return None
    if data.get("k") != kind or data.get("s") != server_id or data.get("p") != port:
        return None
    if int(data.get("e", 0)) < time.time():
        return None
    return str(data.get("m") or "") or None


def label(server: dict[str, Any]) -> str:
    from app.services.sandbox import sandbox_name

    return sandbox_name(server).removeprefix("ws-")


def origin(server: dict[str, Any], port: int) -> str:
    return f"http://{port}--{label(server)}.{settings.preview_domain}:{settings.preview_port}"


def check_port(port: int) -> None:
    if not 1 <= port <= 65535:
        raise PreviewError("Port must be 1-65535")
    if port == RUNTIME_PORT:
        raise PreviewError(f"Port {RUNTIME_PORT} is the sandbox's own command API and is never previewed")


def member_may_open(server: dict[str, Any], member_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT id, name, role FROM members WHERE id = ? AND project_id = ?",
                           (member_id, server["project_id"])).fetchone()
    return dict(row) if row else None


def ticket_url(server: dict[str, Any], port: int, member_id: str) -> str:
    if server.get("exec_mode") != "sandbox":
        raise PreviewError("Previews are for sandbox workspaces")
    check_port(port)
    if not member_may_open(server, member_id):
        raise PreviewError("Only members of this project can open its previews")
    return f"{origin(server, port)}/?{TICKET_PARAM}={sign('t', server['id'], port, member_id, TICKET_SECONDS)}"


def resolve_host(host: str) -> tuple[dict[str, Any], int] | None:
    """`5173--srv-u-nam.localhost:8102` -> (that sandbox server, 5173)."""
    name = host.split(":", 1)[0].lower()
    suffix = "." + settings.preview_domain.lower()
    if not name.endswith(suffix):
        return None
    m = LABEL_RE.match(name[: -len(suffix)])
    if not m:
        return None
    port = int(m["port"])
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM servers WHERE exec_mode = 'sandbox'").fetchall()
    for row in rows:
        server = dict(row)
        if label(server) == m["name"]:
            return server, port
    return None
