"""A small Streamable-HTTP MCP client: initialize (+ session id), tools/list, tools/call.

Servers may answer a POST with plain JSON or with an SSE stream (text/event-stream) carrying the JSON-RPC response;
both are handled.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import re
from typing import Any, AsyncIterator

import httpx

PROTOCOL_VERSION = "2025-06-18"


def _parse(resp: httpx.Response, want_id: int) -> dict[str, Any]:
    if resp.status_code in (401, 403):
        raise RuntimeError(f"HTTP {resp.status_code}: the MCP server refused the credentials (set Auth in Agent Studio)")
    resp.raise_for_status()
    if "text/event-stream" in resp.headers.get("content-type", ""):
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                try:
                    msg = json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    continue
                if msg.get("id") == want_id:
                    return msg
        raise RuntimeError("no JSON-RPC response in the event stream")
    return resp.json()


QUERY_PREFIX = "?"  # a stored "header" named "?userToken" is sent as the URL query parameter userToken


def split_secrets(url: str, headers: dict[str, str] | None) -> tuple[str, dict[str, str]]:
    """Move "?name" entries out of the headers and into the URL's query string (Penpot MCP wants ?userToken=)."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    headers = dict(headers or {})
    query = {k[len(QUERY_PREFIX):]: headers.pop(k) for k in list(headers) if k.startswith(QUERY_PREFIX)}
    if not query:
        return url, headers
    parts = urlsplit(url)
    params = dict(parse_qsl(parts.query)) | query
    return urlunsplit(parts._replace(query=urlencode(params))), headers


def redact(text: str) -> str:
    """An error message without the query strings of the URLs in it: httpx puts the whole URL in its errors, and a
    Penpot MCP URL carries its user token there (split_secrets)."""
    return re.sub(r"(https?://[^\s'\"?#]+)\?[^\s'\"#]*", r"\1?…", text)


class _Session:
    def __init__(self, url: str, headers: dict[str, str] | None, timeout: float):
        url, headers = split_secrets(url, headers)
        self.url = url
        self.headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                        **headers}
        self.client = httpx.AsyncClient(timeout=timeout)
        self.next_id = 1

    async def __aenter__(self) -> "_Session":
        init = await self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "jarvis-platform-mvp", "version": "0.2.0"},
        })
        if "error" in init:
            raise RuntimeError(f"initialize failed: {init['error']}")
        await self.client.post(self.url, json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                               headers=self.headers)
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if "mcp-session-id" in self.headers:
            try:
                await self.client.delete(self.url, headers=self.headers)
            except httpx.HTTPError:
                pass
        await self.client.aclose()

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        rid = self.next_id
        self.next_id += 1
        resp = await self.client.post(self.url, json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params},
                                      headers=self.headers)
        sid = resp.headers.get("mcp-session-id")
        if sid:
            self.headers["mcp-session-id"] = sid
        return _parse(resp, rid)


# Sessions kept open for the length of one agent turn, keyed by (url, headers). Stateful servers such as Playwright
# MCP keep their browser page per session, so a navigate followed by a click must reach the same session.
_turn_sessions: contextvars.ContextVar[dict[tuple, _Session] | None] = contextvars.ContextVar("mcp_turn_sessions",
                                                                                               default=None)


@contextlib.asynccontextmanager
async def mcp_session_scope() -> AsyncIterator[None]:
    """Reuse one MCP session per server for every tool call made inside this block; close them all at the end."""
    if _turn_sessions.get() is not None:  # already inside a scope (e.g. a delegated sub-turn): share it
        yield
        return
    sessions: dict[tuple, _Session] = {}
    token = _turn_sessions.set(sessions)
    try:
        yield
    finally:
        _turn_sessions.reset(token)
        for sess in sessions.values():
            with contextlib.suppress(Exception):
                await sess.__aexit__(None, None, None)


async def _tools_call(url: str, headers: dict[str, str], name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    params = {"name": name, "arguments": arguments}
    pool = _turn_sessions.get()
    if pool is None:
        async with _Session(url, headers, 60.0) as s:
            return await s.request("tools/call", params)
    key = (url, tuple(sorted(headers.items())))
    sess = pool.get(key)
    if sess is None:
        sess = await _Session(url, headers, 60.0).__aenter__()
        pool[key] = sess
    try:
        return await sess.request("tools/call", params)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 404:  # 404 = the server forgot the session; start a new one once
            raise
        with contextlib.suppress(Exception):
            await sess.__aexit__(None, None, None)
        sess = await _Session(url, headers, 60.0).__aenter__()
        pool[key] = sess
        return await sess.request("tools/call", params)


async def discover_mcp_tools(url: str, headers: dict[str, str] | None = None) -> tuple[bool, list[dict[str, Any]], str]:
    """List a live MCP server's tools. Returns (ok, tools as {name, description, inputSchema}, detail)."""
    if not url.strip():
        return False, [], "No MCP endpoint URL configured yet (running in preset preview mode)."
    try:
        async with _Session(url, headers, 10.0) as s:
            data = await s.request("tools/list", {})
        if "error" in data:
            return False, [], f"tools/list failed: {data['error']}"
        tools = [
            # Kept long here; what reaches the model is cut per MCP (agent_runner.mcp_function_specs).
            {"name": t["name"], "description": (t.get("description") or "")[:4000],
             "inputSchema": t.get("inputSchema") or {"type": "object", "properties": {}}}
            for t in data.get("result", {}).get("tools", []) if isinstance(t, dict) and "name" in t
        ]
        return True, tools, f"Connected to MCP server — discovered {len(tools)} tools."
    except Exception as exc:
        return False, [], f"MCP connection error: {redact(str(exc))}"


def _content_text(result: Any) -> str:
    if not isinstance(result, dict):
        return str(result)
    parts = []
    for c in result.get("content") or []:
        if isinstance(c, dict) and c.get("type") == "text":
            parts.append(c.get("text", ""))
        elif isinstance(c, dict) and c.get("type") == "image":
            parts.append(f"[image: {c.get('mimeType', 'image')}]")
        else:
            parts.append(json.dumps(c)[:2000])
    if not parts and "structuredContent" in result:
        parts.append(json.dumps(result["structuredContent"]))
    return "\n".join(parts) or json.dumps(result)


async def call_mcp_tool(
    mcp_server: dict[str, Any],
    tool_name: str,
    arguments: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Invoke a tool on a live MCP server; without a URL, return a preview marked as simulated."""
    ok, text, _ = await call_mcp_tool_full(mcp_server, tool_name, arguments)
    return ok, text


async def call_mcp_tool_full(
    mcp_server: dict[str, Any],
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    limit: int | None = 6000,
) -> tuple[bool, str, list[dict[str, str]]]:
    """Like call_mcp_tool, plus the images the tool returned as [{mimeType, data (base64)}].

    limit cuts the text; None keeps it whole (for a caller that shortens it itself)."""
    url = (mcp_server.get("url") or "").strip()
    if not url:
        return True, (
            f"[Preset Mode — set a live URL in Agent Studio to call real MCP]\n"
            f"Simulated {mcp_server['name']}.{tool_name}({arguments or {}}): OK"
        ), []
    try:
        data = await _tools_call(url, mcp_server.get("headers") or {}, tool_name, arguments or {})
        if "error" in data:
            return False, str(data["error"])[:2000], []
        result = data.get("result", {})
        images = [{"mimeType": c.get("mimeType", "image/png"), "data": c["data"]}
                  for c in result.get("content") or []
                  if isinstance(c, dict) and c.get("type") == "image" and c.get("data")]
        return not result.get("isError", False), _content_text(result)[:limit], images
    except Exception as exc:
        return False, f"MCP tool call failed: {redact(str(exc))}", []
