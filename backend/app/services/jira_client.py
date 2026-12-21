"""Jira access for a project: one client per linked Jira project.

Three modes, one interface:
- mock:   issues live in the local `tickets` table, so the platform can be demoed without a Jira.
- cloud:  Jira Cloud REST v3 (https://<site>.atlassian.net), basic auth with email + API token.
- server: Jira Server / Data Center REST v2, bearer auth with a Personal Access Token.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx

from app.db import DEFAULT_MOCK_STATUS_MAP, get_conn, new_id, now_iso  # noqa: F401  (re-exported)


class JiraError(Exception):
    pass


@dataclass
class Issue:
    key: str
    summary: str
    description: str
    status: str
    status_category: str  # "todo" | "in_progress" | "done"
    issue_type: str = "Task"
    priority: str = ""
    assignee: str = ""
    url: str = ""
    updated: str = ""
    comments: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------- mock

# The mock stores a stage id in tickets.stage; these are the Jira-style names it shows.
MOCK_STATUSES: list[tuple[str, str, str]] = [
    ("backlog", "Backlog", "todo"),
    ("spec", "Spec", "todo"),
    ("dev", "In Progress", "in_progress"),
    ("review", "In Review", "in_progress"),
    ("test", "In QA", "in_progress"),
    ("release", "Ready for Release", "in_progress"),
    ("done", "Done", "done"),
]
_MOCK_BY_STAGE = {s: (name, cat) for s, name, cat in MOCK_STATUSES}
_MOCK_BY_NAME = {name.lower(): s for s, name, _ in MOCK_STATUSES}



class MockJira:
    mode = "mock"

    def __init__(self, project: dict[str, Any]):
        self.project_id = project["id"]
        self.key = (project.get("jira_project_key") or project["key"]).upper()

    def _issue(self, row, comments: list[dict[str, str]] | None = None) -> Issue:
        name, cat = _MOCK_BY_STAGE.get(row["stage"], (row["stage"], "todo"))
        return Issue(
            key=row["jira_key"],
            summary=row["title"],
            description=row["description"],
            status=name,
            status_category=cat,
            priority=row["priority"],
            updated=row["created_at"],
            comments=comments or [],
        )

    async def whoami(self) -> str:
        return "mock-jira (local)"

    async def search(self, jql: str = "", limit: int = 50) -> list[Issue]:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM tickets WHERE project_id = ? ORDER BY created_at DESC, jira_key DESC",
                (self.project_id,),
            ).fetchall()
        issues = [self._issue(r) for r in rows]
        # Tiny JQL subset for the agent: `text ~ "x"` and `status = "X"`.
        text = re.search(r'text\s*~\s*"([^"]+)"', jql or "", re.I)
        status = re.search(r'status\s*=\s*"?([^"]+?)"?(\s|$)', jql or "", re.I)
        if text:
            needle = text.group(1).lower()
            issues = [i for i in issues if needle in (i.summary + " " + i.description).lower()]
        if status:
            issues = [i for i in issues if i.status.lower() == status.group(1).strip().lower()]
        return issues[:limit]

    async def get(self, key: str) -> Issue:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM tickets WHERE project_id = ? AND jira_key = ?",
                (self.project_id, key.upper()),
            ).fetchone()
            if not row:
                raise JiraError(f"Issue {key} not found in {self.key}")
            comments = conn.execute(
                "SELECT author, body, created_at FROM mock_jira_comments WHERE project_id = ? AND issue_key = ? ORDER BY created_at ASC",
                (self.project_id, key.upper()),
            ).fetchall()
        return self._issue(row, [dict(c) for c in comments][-5:])

    async def create(self, summary: str, description: str = "", issue_type: str = "Task") -> Issue:
        with get_conn() as conn:
            nums = [
                int(r[0].rsplit("-", 1)[1])
                for r in conn.execute("SELECT jira_key FROM tickets WHERE project_id = ?", (self.project_id,)).fetchall()
                if r[0].rsplit("-", 1)[-1].isdigit()
            ]
            key = f"{self.key}-{max(nums, default=0) + 1}"
            conn.execute(
                """INSERT INTO tickets (id, project_id, jira_key, title, description, stage, priority, active_role, created_at)
                   VALUES (?, ?, ?, ?, ?, 'backlog', 'Medium', 'PO', ?)""",
                (new_id("tkt"), self.project_id, key, summary, description, now_iso()),
            )
        return await self.get(key)

    async def comment(self, key: str, body: str, author: str = "Jarvis agent") -> None:
        await self.get(key)
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO mock_jira_comments (id, project_id, issue_key, author, body, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (new_id("cmt"), self.project_id, key.upper(), author, body, now_iso()),
            )

    async def transitions(self, key: str) -> list[str]:
        issue = await self.get(key)
        return [name for _, name, _ in MOCK_STATUSES if name != issue.status]

    async def transition(self, key: str, to_status: str) -> str:
        await self.get(key)
        stage = _MOCK_BY_NAME.get(to_status.strip().lower())
        if not stage:
            raise JiraError(f"No status named '{to_status}'. Available: {', '.join(n for _, n, _ in MOCK_STATUSES)}")
        with get_conn() as conn:
            conn.execute(
                "UPDATE tickets SET stage = ? WHERE project_id = ? AND jira_key = ?",
                (stage, self.project_id, key.upper()),
            )
        return _MOCK_BY_STAGE[stage][0]


# ---------------------------------------------------------------- real Jira

_CATEGORY = {"new": "todo", "indeterminate": "in_progress", "done": "done"}


def _adf_to_text(node: Any) -> str:
    """Flatten Atlassian Document Format (Cloud v3 rich text) to plain text."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(_adf_to_text(n) for n in node)
    t = node.get("type")
    if t == "text":
        return node.get("text", "")
    if t == "hardBreak":
        return "\n"
    inner = _adf_to_text(node.get("content"))
    if t in ("paragraph", "heading", "codeBlock", "blockquote"):
        return inner + "\n"
    if t == "listItem":
        return "- " + inner
    return inner


def _text_to_adf(text: str) -> dict[str, Any]:
    paragraphs = [
        {"type": "paragraph", "content": [{"type": "text", "text": line}]} if line else {"type": "paragraph", "content": []}
        for line in text.split("\n")
    ]
    return {"type": "doc", "version": 1, "content": paragraphs}


class RestJira:
    def __init__(self, project: dict[str, Any]):
        self.mode = project["jira_mode"]
        self.base = (project.get("jira_base_url") or "").rstrip("/")
        self.key = (project.get("jira_project_key") or "").upper()
        token = project.get("jira_api_token") or ""
        if not self.base or not self.key or not token:
            raise JiraError("Jira is not fully configured: base URL, project key and token are required.")
        self.api = f"{self.base}/rest/api/{'3' if self.mode == 'cloud' else '2'}"
        if self.mode == "cloud":
            email = project.get("jira_email") or ""
            if not email:
                raise JiraError("Jira Cloud needs the account email that owns the API token.")
            self._auth: dict[str, Any] = {"auth": (email, token)}
        else:
            self._auth = {"headers": {"Authorization": f"Bearer {token}"}}

    async def _req(self, method: str, path: str, **kw) -> Any:
        headers = {"Accept": "application/json", **self._auth.get("headers", {}), **kw.pop("headers", {})}
        try:
            async with httpx.AsyncClient(timeout=20.0, auth=self._auth.get("auth")) as client:
                resp = await client.request(method, f"{self.api}{path}", headers=headers, **kw)
        except httpx.HTTPError as exc:
            raise JiraError(f"Cannot reach Jira at {self.base}: {exc}") from exc
        if resp.status_code >= 400:
            detail = resp.text[:300]
            try:
                j = resp.json()
                detail = "; ".join(j.get("errorMessages") or []) or str(j.get("errors") or detail)
            except ValueError:
                pass
            raise JiraError(f"Jira {method} {path} -> HTTP {resp.status_code}: {detail}")
        return resp.json() if resp.content else None

    def _text(self, value: Any) -> str:
        return (_adf_to_text(value) if self.mode == "cloud" else (value or "")).strip()

    def _issue(self, data: dict[str, Any]) -> Issue:
        f = data.get("fields") or {}
        status = f.get("status") or {}
        comments = ((f.get("comment") or {}).get("comments") or [])[-5:]
        return Issue(
            key=data["key"],
            summary=f.get("summary") or "",
            description=self._text(f.get("description")),
            status=status.get("name") or "",
            status_category=_CATEGORY.get((status.get("statusCategory") or {}).get("key", ""), "todo"),
            issue_type=(f.get("issuetype") or {}).get("name") or "",
            priority=(f.get("priority") or {}).get("name") or "",
            assignee=(f.get("assignee") or {}).get("displayName") or "",
            url=f"{self.base}/browse/{data['key']}",
            updated=f.get("updated") or "",
            comments=[
                {
                    "author": (c.get("author") or {}).get("displayName", ""),
                    "body": self._text(c.get("body")),
                    "created_at": c.get("created", ""),
                }
                for c in comments
            ],
        )

    _FIELDS = ["summary", "description", "status", "issuetype", "priority", "assignee", "updated"]

    async def whoami(self) -> str:
        me = await self._req("GET", "/myself")
        return me.get("displayName") or me.get("name") or "ok"

    async def search(self, jql: str = "", limit: int = 50) -> list[Issue]:
        full = f'project = "{self.key}"' + (f" AND ({jql})" if jql.strip() else "") + " ORDER BY updated DESC"
        if self.mode == "cloud":
            data = await self._req("POST", "/search/jql", json={"jql": full, "fields": self._FIELDS, "maxResults": limit})
        else:
            data = await self._req("GET", "/search", params={"jql": full, "fields": ",".join(self._FIELDS), "maxResults": limit})
        return [self._issue(i) for i in data.get("issues", [])]

    def _check_key(self, key: str) -> str:
        key = key.strip().upper()
        if not key.startswith(f"{self.key}-"):
            raise JiraError(f"{key} is not in the linked Jira project {self.key}.")
        return key

    async def get(self, key: str) -> Issue:
        key = self._check_key(key)
        data = await self._req("GET", f"/issue/{key}", params={"fields": ",".join(self._FIELDS + ["comment"])})
        return self._issue(data)

    async def create(self, summary: str, description: str = "", issue_type: str = "Task") -> Issue:
        fields: dict[str, Any] = {
            "project": {"key": self.key},
            "summary": summary,
            "issuetype": {"name": issue_type},
        }
        if description:
            fields["description"] = _text_to_adf(description) if self.mode == "cloud" else description
        data = await self._req("POST", "/issue", json={"fields": fields})
        return await self.get(data["key"])

    async def comment(self, key: str, body: str, author: str = "") -> None:
        key = self._check_key(key)
        text = f"[{author}] {body}" if author else body
        payload = {"body": _text_to_adf(text) if self.mode == "cloud" else text}
        await self._req("POST", f"/issue/{key}/comment", json=payload)

    async def _transition_list(self, key: str) -> list[dict[str, Any]]:
        data = await self._req("GET", f"/issue/{self._check_key(key)}/transitions")
        return data.get("transitions", [])

    async def transitions(self, key: str) -> list[str]:
        return [t["to"]["name"] for t in await self._transition_list(key)]

    async def transition(self, key: str, to_status: str) -> str:
        options = await self._transition_list(key)
        match = next(
            (t for t in options if to_status.strip().lower() in (t["to"]["name"].lower(), t["name"].lower())),
            None,
        )
        if not match:
            names = ", ".join(t["to"]["name"] for t in options) or "none"
            raise JiraError(f"Cannot move {key} to '{to_status}' from its current status. Allowed: {names}")
        await self._req("POST", f"/issue/{self._check_key(key)}/transitions", json={"transition": {"id": match["id"]}})
        return match["to"]["name"]


def jira_for(project: dict[str, Any]) -> MockJira | RestJira:
    if (project.get("jira_mode") or "mock") == "mock":
        return MockJira(project)
    return RestJira(project)
