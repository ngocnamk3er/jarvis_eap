"""A mock Jira MCP server over the platform's mock Jira, so agents use Jira through MCP before a real Jira exists.

Endpoint: POST /mcp/jira/{project_id} (MCP Streamable HTTP, stateless, JSON responses).

Tool names follow the Atlassian Rovo MCP server (https://mcp.atlassian.com/v1/mcp) as listed in its supported-tools
page, so moving to a real Jira Cloud means changing the preset's URL and credentials. Rovo publishes no parameter
schemas; the parameters here follow Atlassian's own usage examples (cloudId, issueIdOrKey, jql, projectKey,
issueType, commentBody...) and are otherwise a best guess. cloudId is accepted and ignored.

The caller's identity comes from the X-Jira-User header (each agent's preset sets its own), standing in for the
account a real API token belongs to.
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from app.db import get_conn, now_iso
from app.services.jira_client import MOCK_STATUSES, JiraError, MockJira

router = APIRouter(tags=["mock-jira-mcp"])

MOCK_CLOUD_ID = "mock-cloud-id"
ISSUE_TYPES = ["Task", "Story", "Bug", "Epic"]
PRIORITIES = ["Highest", "High", "Medium", "Low", "Lowest"]
_TRANSITION_IDS = {name: str((i + 1) * 10) for i, (_, name, _) in enumerate(MOCK_STATUSES)}

_cloud = {"cloudId": {"type": "string", "description": "Site cloud ID or URL (from getAccessibleAtlassianResources)."}}
_key = {"issueIdOrKey": {"type": "string", "description": "Issue key, e.g. PAY-412."}}


def _tool(name: str, description: str, props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": props, "required": required}}


TOOLS: list[dict[str, Any]] = [
    _tool("atlassianUserInfo", "Retrieve the current authenticated user's account information.", {}, []),
    _tool("getAccessibleAtlassianResources",
          "List the Atlassian sites and apps you can access, with their cloudId values.", {}, []),
    _tool("listJiraProjects", "Get visible Jira spaces (projects).", {**_cloud}, []),
    _tool("listJiraProjectIssueTypesMetadata", "Get the issue types of a project.",
          {**_cloud, "projectIdOrKey": {"type": "string"}}, ["projectIdOrKey"]),
    _tool("searchJiraIssuesUsingJql", "Search work items using JQL, e.g. project = PAY AND status = \"In QA\".",
          {**_cloud, "jql": {"type": "string"}, "fields": {"type": "array", "items": {"type": "string"}},
           "maxResults": {"type": "integer"}}, ["jql"]),
    _tool("getJiraIssue", "Get a work item by ID or key: summary, status, description, recent comments.",
          {**_cloud, **_key}, ["issueIdOrKey"]),
    _tool("createJiraIssue", "Create a new work item. description is markdown.",
          {**_cloud, "projectKey": {"type": "string"}, "issueType": {"type": "string", "enum": ISSUE_TYPES},
           "summary": {"type": "string"}, "description": {"type": "string"},
           "priority": {"type": "string", "enum": PRIORITIES}, "assignee": {"type": "string"}},
          ["projectKey", "issueType", "summary"]),
    _tool("editJiraIssue", "Edit an existing work item's editable fields (summary, description, priority).",
          {**_cloud, **_key, "fields": {"type": "object", "properties": {
              "summary": {"type": "string"}, "description": {"type": "string"},
              "priority": {"type": "string", "enum": PRIORITIES}}}},
          ["issueIdOrKey", "fields"]),
    _tool("addOrEditJiraIssueComment", "Add a comment to a work item. commentBody is markdown.",
          {**_cloud, **_key, "commentBody": {"type": "string"}}, ["issueIdOrKey", "commentBody"]),
    _tool("listJiraIssueTransitions", "Get the available workflow transitions for a work item.",
          {**_cloud, **_key}, ["issueIdOrKey"]),
    _tool("transitionJiraIssue", "Transition a work item to a new status (use a transition id from listJiraIssueTransitions).",
          {**_cloud, **_key, "transition": {"type": "object", "properties": {"id": {"type": "string"}},
                                            "required": ["id"]}},
          ["issueIdOrKey", "transition"]),
    _tool("lookupJiraAccountId", "Look up a user account ID by display name or email.",
          {**_cloud, "searchString": {"type": "string"}}, ["searchString"]),
]


def _issue_json(issue, base: str) -> dict[str, Any]:
    return {
        "key": issue.key,
        "self": f"{base}/browse/{issue.key}",
        "fields": {
            "summary": issue.summary,
            "description": issue.description,
            "status": {"name": issue.status, "statusCategory": issue.status_category,
                       "transitionId": _TRANSITION_IDS.get(issue.status)},
            "issuetype": {"name": issue.issue_type},
            "priority": {"name": issue.priority},
            "comment": {"comments": [{"author": c["author"], "body": c["body"], "created": c.get("created_at", "")}
                                     for c in issue.comments]},
        },
    }


async def _call(project: dict[str, Any], user: str, name: str, args: dict[str, Any]) -> Any:
    jira = MockJira(project)
    base = f"https://mock-jira.local/{jira.key}"
    if name == "atlassianUserInfo":
        return {"account_id": f"mock:{user}", "name": user, "email": f"{user.lower().replace(' ', '.')}@mock.local"}
    if name == "getAccessibleAtlassianResources":
        return [{"id": MOCK_CLOUD_ID, "name": "Jarvis mock Jira", "url": base, "scopes": ["read:jira-work", "write:jira-work"]}]
    if name == "listJiraProjects":
        return {"values": [{"key": jira.key, "name": project["name"]}]}
    if name == "listJiraProjectIssueTypesMetadata":
        _own_project(jira, args.get("projectIdOrKey", ""))
        return {"issueTypes": [{"name": t} for t in ISSUE_TYPES]}
    if name == "searchJiraIssuesUsingJql":
        issues = await jira.search(str(args.get("jql") or ""), limit=int(args.get("maxResults") or 50))
        return {"total": len(issues), "issues": [_issue_json(i, base) for i in issues]}
    if name == "lookupJiraAccountId":
        needle = str(args.get("searchString", "")).lower()
        with get_conn() as conn:
            rows = conn.execute("SELECT name, email FROM members WHERE project_id = ?", (project["id"],)).fetchall()
        return [{"accountId": f"mock:{r['name']}", "displayName": r["name"], "emailAddress": r["email"]}
                for r in rows if needle in (r["name"] + " " + r["email"]).lower()]

    if name == "createJiraIssue":
        _own_project(jira, args.get("projectKey", ""))
        summary = str(args.get("summary", "")).strip()
        if not summary:
            raise JiraError("summary is required")
        issue = await jira.create(summary, str(args.get("description", "")), str(args.get("issueType") or "Task"))
        if args.get("priority"):
            _set(jira, issue.key, priority=str(args["priority"]))
        await jira.comment(issue.key, f"Created by {user}.", author="Jira")
        return {"key": issue.key, "self": f"{base}/browse/{issue.key}"}

    key = str(args.get("issueIdOrKey", "")).upper()
    if name == "getJiraIssue":
        return _issue_json(await jira.get(key), base)
    if name == "editJiraIssue":
        await jira.get(key)
        fields = args.get("fields") or {}
        changes = {k: str(fields[k]) for k in ("summary", "description", "priority") if k in fields}
        if not changes:
            raise JiraError("fields must set summary, description or priority")
        _set(jira, key, **changes)
        return {"key": key, "updated": sorted(changes)}
    if name == "addOrEditJiraIssueComment":
        body = str(args.get("commentBody", "")).strip()
        if not body:
            raise JiraError("commentBody is required")
        await jira.comment(key, body, author=user)
        return {"issueKey": key, "author": user, "created": now_iso()}
    if name == "listJiraIssueTransitions":
        issue = await jira.get(key)
        return {"transitions": [{"id": _TRANSITION_IDS[n], "name": n, "to": {"name": n}}
                                for _, n, _ in MOCK_STATUSES if n != issue.status]}
    if name == "transitionJiraIssue":
        tid = str((args.get("transition") or {}).get("id", ""))
        target = next((n for n, i in _TRANSITION_IDS.items() if i == tid), None)
        if not target:
            raise JiraError(f"Unknown transition id '{tid}'. Use listJiraIssueTransitions.")
        return {"key": key, "status": await jira.transition(key, target)}
    raise JiraError(f"Unknown tool {name}")


def _own_project(jira: MockJira, key: str) -> None:
    if key and key.upper() != jira.key:
        raise JiraError(f"Project {key} not found or not visible (this site has {jira.key}).")


def _set(jira: MockJira, key: str, **changes: str) -> None:
    cols = {"summary": "title", "description": "description", "priority": "priority"}
    with get_conn() as conn:
        for f, v in changes.items():
            conn.execute(f"UPDATE tickets SET {cols[f]} = ? WHERE project_id = ? AND jira_key = ?",
                         (v, jira.project_id, key))


def _result(rid: Any, result: Any) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": result})


@router.post("/mcp/jira/{project_id}")
async def mcp_endpoint(project_id: str, request: Request):
    try:
        msg = await request.json()
    except ValueError:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}, 400)
    if "id" not in msg:  # notifications, e.g. notifications/initialized
        return Response(status_code=202)
    rid, method = msg.get("id"), msg.get("method")
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if not row:
        return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {"code": -32001, "message": "Unknown site"}}, 404)
    project = dict(row)
    if method == "initialize":
        return _result(rid, {"protocolVersion": (msg.get("params") or {}).get("protocolVersion", "2025-06-18"),
                             "capabilities": {"tools": {}},
                             "serverInfo": {"name": "jarvis-mock-jira-mcp", "version": "0.1.0"}})
    if method == "ping":
        return _result(rid, {})
    if method == "tools/list":
        return _result(rid, {"tools": TOOLS})
    if method == "tools/call":
        params = msg.get("params") or {}
        user = request.headers.get("x-jira-user") or "jarvis-bot"
        try:
            data = await _call(project, user, str(params.get("name", "")), params.get("arguments") or {})
            return _result(rid, {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]})
        except JiraError as exc:
            return _result(rid, {"content": [{"type": "text", "text": str(exc)}], "isError": True})
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Method not found: {method}"}})


@router.get("/mcp/jira/{project_id}")
def mcp_no_stream(project_id: str):
    return Response(status_code=405)  # no server-initiated stream


@router.delete("/mcp/jira/{project_id}")
def mcp_end_session(project_id: str):
    return Response(status_code=200)
