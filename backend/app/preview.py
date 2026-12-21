"""Preview proxy: serves http://<port>--<sandbox>.<preview_domain>:<preview_port>/... from that port inside a
member's workspace sandbox (see app.services.preview for the model and who may open one).

Run it as its own process, on its own port, so previews never share an origin with the Jarvis UI or API:
    uvicorn app.preview:app --host 127.0.0.1 --port 8102

Traffic goes through the sandbox-router (the only thing the sandboxes' NetworkPolicy lets in), to the pod's IP:
the dev server then sees `Host: <pod ip>:<port>`, which Vite and Next accept without extra config. HTTP and
WebSocket (hot reload) are both proxied. The router rejects HEAD/OPTIONS and decodes gzip without fixing the
headers, so HEAD is sent as GET, compression is turned off upstream, and Content-Encoding/Length are dropped.
"""
from __future__ import annotations

import asyncio
import html
import time
from typing import Any
from urllib.parse import parse_qsl, urlencode

import httpx
import websockets
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from starlette.websockets import WebSocket, WebSocketDisconnect

from app.config import settings
from app.services import preview, sandbox

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "host"}
REQUEST_DROP = HOP | {"accept-encoding", "authorization", "cookie", "origin"}  # Content-Length is kept: some
RESPONSE_DROP = HOP | {"content-encoding", "content-length"}                 # servers read only that
METHODS = {"GET", "HEAD", "POST", "PUT", "DELETE", "PATCH"}
POD_IP_TTL = 30.0

_pod_ips: dict[str, tuple[str, float]] = {}
_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0))
    return _client


def _page(status: int, title: str, body: str) -> HTMLResponse:
    return HTMLResponse(
        f"<!doctype html><meta charset=utf-8><title>{html.escape(title)}</title>"
        "<body style='font-family:system-ui,sans-serif;max-width:640px;margin:60px auto;color:#1e293b'>"
        f"<h2>{html.escape(title)}</h2>{body}<p style='color:#64748b;font-size:13px'>Jarvis preview</p></body>",
        status_code=status, headers={"Cache-Control": "no-store"})


async def pod_ip(server: dict[str, Any], fresh: bool = False) -> str | None:
    name = sandbox.sandbox_name(server)
    hit = _pod_ips.get(name)
    if hit and not fresh and time.monotonic() - hit[1] < POD_IP_TTL:
        return hit[0]
    code, out = await sandbox._kubectl("get", "pod", name, "-o", "jsonpath={.status.podIP}", timeout=15)
    ip = out.strip() if code == 0 else ""
    if not ip:
        _pod_ips.pop(name, None)
        return None
    _pod_ips[name] = (ip, time.monotonic())
    return ip


def _router_headers(server: dict[str, Any], port: int, ip: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {sandbox._router_token()}", "X-Sandbox-ID": sandbox.sandbox_name(server),
            "X-Sandbox-Namespace": settings.sandbox_namespace, "X-Sandbox-Port": str(port),
            "X-Sandbox-Pod-IP": ip}


def _raw_path(scope) -> str:
    raw = scope.get("raw_path")
    return raw.decode("latin-1") if isinstance(raw, bytes) and raw else scope.get("path", "/")


def _app_cookies(cookies: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookies.items() if k != preview.COOKIE)


def _session(conn_cookies: dict[str, str], server: dict[str, Any], port: int) -> str | None:
    token = conn_cookies.get(preview.COOKIE)
    member_id = preview.verify(token, "s", server["id"], port) if token else None
    return member_id if member_id and preview.member_may_open(server, member_id) else None


def _not_running(server: dict[str, Any], port: int) -> HTMLResponse:
    return _page(502, f"Nothing is answering on port {port}",
                 f"<p>The workspace <b>{html.escape(server['name'])}</b> has no web server listening on "
                 f"<code>0.0.0.0:{port}</code>.</p><p>Start it so it listens on all interfaces, not only "
                 "localhost, e.g.</p><pre style='background:#f1f5f9;padding:12px;border-radius:8px'>"
                 f"npm run dev -- --host 0.0.0.0 --port {port}      # Vite\n"
                 f"npx next dev -H 0.0.0.0 -p {port}                # Next.js\n"
                 f"python3 -m http.server {port}                     # static files</pre>"
                 "<p>Then reload this page.</p>")


async def _http_proxy(request: Request, server: dict[str, Any], port: int) -> Response:
    own_origin = preview.origin(server, port)
    query = request.url.query
    if preview.TICKET_PARAM in request.query_params:
        member_id = preview.verify(request.query_params[preview.TICKET_PARAM], "t", server["id"], port)
        if not member_id or not preview.member_may_open(server, member_id):
            return _page(401, "This preview link has expired", "<p>Open it again from Jarvis (Servers → Preview).</p>")
        rest = urlencode([(k, v) for k, v in parse_qsl(query, keep_blank_values=True) if k != preview.TICKET_PARAM])
        resp = RedirectResponse(request.url.path + (f"?{rest}" if rest else ""), status_code=302)
        resp.set_cookie(preview.COOKIE, preview.sign("s", server["id"], port, member_id, preview.SESSION_SECONDS),
                        max_age=preview.SESSION_SECONDS, httponly=True, samesite="lax", path="/")
        return resp

    if not _session(request.cookies, server, port):
        return _page(401, "Open this preview from Jarvis",
                     "<p>Previews of a workspace are open to members of its project. Use <b>Servers → Preview</b> "
                     "in Jarvis to get in.</p>")
    if request.method not in METHODS:
        return Response(status_code=405)
    sent_origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD") and sent_origin and sent_origin != own_origin:
        return Response("Cross-site request refused", status_code=403)

    ip = await pod_ip(server)
    if not ip:
        return _page(503, "This workspace is not running",
                     f"<p><b>{html.escape(server['name'])}</b> is suspended or starting. Run any command on it "
                     "from Jarvis to wake it, start your dev server, then reload.</p>")
    upstream = f"http://{ip}:{port}"
    headers = {k: v for k, v in request.headers.items()
               if k.lower() not in REQUEST_DROP and not k.lower().startswith("x-sandbox-")}
    headers.update(_router_headers(server, port, ip))
    headers.update({"Accept-Encoding": "identity", "X-Forwarded-Host": request.headers.get("host", ""),
                    "X-Forwarded-Proto": "http"})
    if sent_origin:
        headers["Origin"] = upstream  # the dev server sees a same-origin request (checked above)
    cookies = _app_cookies(request.cookies)
    if cookies:
        headers["Cookie"] = cookies
    method = "GET" if request.method == "HEAD" else request.method
    url = settings.sandbox_router_url.rstrip("/") + _raw_path(request.scope) + (f"?{query}" if query else "")
    body = request.stream() if method not in ("GET", "DELETE") else None
    try:
        resp = await _http().send(_http().build_request(method, url, headers=headers, content=body), stream=True)
    except httpx.HTTPError as exc:
        print(f"preview: router error for {server['id']}:{port}: {exc!r}", flush=True)
        return _page(502, "The sandbox router does not answer", "<p>Is the kata-poc cluster up?</p>")

    if resp.status_code in (502, 504) and "application/json" in resp.headers.get("content-type", ""):
        detail = (await resp.aread()).decode(errors="replace")
        await resp.aclose()
        if "backend sandbox" in detail:  # the router's own error: nothing listens on that port
            _pod_ips.pop(sandbox.sandbox_name(server), None)
            return _not_running(server, port)
        return Response(detail, status_code=resp.status_code, media_type="application/json")

    out_headers = []
    for k, v in resp.headers.multi_items():
        lk = k.lower()
        if lk in RESPONSE_DROP:
            continue
        if lk == "location" and v.startswith(upstream):
            v = own_origin + v[len(upstream):]
        out_headers.append((k, v))

    if request.method == "HEAD":
        await resp.aclose()
        r = Response(status_code=resp.status_code)
    else:
        async def body_iter():
            try:
                async for chunk in resp.aiter_raw():
                    yield chunk
            finally:
                await resp.aclose()

        r = StreamingResponse(body_iter(), status_code=resp.status_code)
    r.raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in out_headers]
    return r


async def _ws_proxy(ws: WebSocket, server: dict[str, Any], port: int) -> None:
    sent_origin = ws.headers.get("origin")
    if not _session(ws.cookies, server, port) or (sent_origin and sent_origin != preview.origin(server, port)):
        await ws.close(code=1008)
        return
    ip = await pod_ip(server)
    if not ip:
        await ws.close(code=1011)
        return
    base = settings.sandbox_router_url.rstrip("/").replace("http://", "ws://", 1).replace("https://", "wss://", 1)
    path = _raw_path(ws.scope) + (f"?{ws.url.query}" if ws.url.query else "")
    headers = _router_headers(server, port, ip)
    cookies = _app_cookies(ws.cookies)
    if cookies:
        headers["Cookie"] = cookies
    try:
        upstream = await websockets.connect(
            base + path, additional_headers=headers, origin=f"http://{ip}:{port}" if sent_origin else None,
            subprotocols=ws.scope.get("subprotocols") or None, open_timeout=20, max_size=16 * 1024 * 1024)
    except (OSError, websockets.InvalidHandshake, asyncio.TimeoutError):
        await ws.close(code=1011)
        return
    await ws.accept(subprotocol=upstream.subprotocol)

    async def to_upstream():
        try:
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    break
                if msg.get("text") is not None:
                    await upstream.send(msg["text"])
                elif msg.get("bytes") is not None:
                    await upstream.send(msg["bytes"])
        except (WebSocketDisconnect, websockets.ConnectionClosed):
            pass

    async def to_client():
        try:
            async for msg in upstream:
                if isinstance(msg, str):
                    await ws.send_text(msg)
                else:
                    await ws.send_bytes(msg)
        except (WebSocketDisconnect, websockets.ConnectionClosed, RuntimeError):
            pass

    tasks = [asyncio.create_task(to_upstream()), asyncio.create_task(to_client())]
    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for t in tasks:
        t.cancel()
    await upstream.close()
    try:
        await ws.close()
    except RuntimeError:
        pass


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            msg = await receive()
            if msg["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif msg["type"] == "lifespan.shutdown":
                if _client is not None:
                    await _client.aclose()
                await send({"type": "lifespan.shutdown.complete"})
                return
    host = dict(scope.get("headers") or []).get(b"host", b"").decode("latin-1")
    found = preview.resolve_host(host)
    if scope["type"] == "websocket":
        ws = WebSocket(scope, receive, send)
        if not found:
            await ws.close(code=1008)
            return
        await _ws_proxy(ws, *found)
        return
    request = Request(scope, receive)
    if not found:
        resp: Response = _page(404, "No such preview",
                               "<p>Preview addresses look like <code>http://5173--srv-u-nam."
                               f"{html.escape(settings.preview_domain)}:{settings.preview_port}/</code>.</p>")
    elif found[1] == preview.RUNTIME_PORT:
        resp = _page(403, f"Port {preview.RUNTIME_PORT} is not previewable",
                     "<p>It is the sandbox's own command API.</p>")
    else:
        resp = await _http_proxy(request, *found)
    await resp(scope, receive, send)
