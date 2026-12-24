"""Creating a project from a template (app.project_templates), and the project's tools afterwards.

The request names a template, the provider picked for each slot with its field values, and the agents to start
with. Everything is checked before anything is written; the project, its people and agents, its workspaces and its
tools are then written in one transaction.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import sqlite3
from typing import Any
from urllib.parse import urlparse

from app.config import settings
from app.db import DEFAULT_MOCK_STATUS_MAP, add_jira_mcp, get_conn, new_id, now_iso
from app.project_templates import AGENT_PROMPTS, TEMPLATES
from app.services import environments
from app.services.mcp_client import discover_mcp_tools

KEY_RE = re.compile(r"^[A-Z][A-Z0-9]{1,15}$")
HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")
SANDBOX_ONLY_ROLES = {"PENTEST"}  # attack tooling never runs on the platform's own machine


class SetupError(ValueError):
    """The request cannot become a project; the message says which field and why."""


def _fill(text: str, key: str, values: dict[str, str] | None = None) -> str:
    out = text.replace("{key}", key.lower()).replace("{KEY}", key.upper())
    for k, v in (values or {}).items():
        out = out.replace("{" + k + "}", v)
    return out


def _values(fields: list[dict[str, Any]], given: dict[str, Any], key: str, where: str) -> dict[str, str]:
    """The field values of one provider (or the template), defaults filled in, required ones checked."""
    out: dict[str, str] = {}
    for f in fields:
        raw = given.get(f["key"])
        v = str(raw).strip() if raw is not None else ""
        if not v and f["default"]:
            v = _fill(f["default"], key)
        if f["required"] and not v:
            raise SetupError(f"{where}: {f['label']} is required")
        if v and f["kind"] == "url" and urlparse(v).scheme not in ("http", "https"):
            raise SetupError(f"{where}: {f['label']} must be an http(s) URL")
        out[f["key"]] = v
    return out


def scope_hosts(target_url: str, extra: str) -> list[str]:
    hosts = [urlparse(target_url).hostname or ""]
    hosts += [h.strip().lower() for h in extra.replace(";", ",").split(",") if h.strip()]
    for h in hosts:
        if not HOST_RE.match(h) and not re.match(r"^\d{1,3}(\.\d{1,3}){3}$", h):
            raise SetupError(f"Scope: '{h}' is not a host name")
    return list(dict.fromkeys(hosts))


def in_scope(url_or_host: str, scope: list[str]) -> bool:
    """A host is in scope when it is one of the scope's hosts or a subdomain of one."""
    host = (urlparse(url_or_host).hostname if "://" in url_or_host else url_or_host.split(":")[0]) or ""
    host = host.lower().rstrip(".")
    return any(host == s or host.endswith("." + s) for s in scope)


def _headers(auth: str, values: dict[str, str]) -> dict[str, str]:
    if auth == "basic" and values.get("username") and values.get("api_token"):
        cred = base64.b64encode(f"{values['username']}:{values['api_token']}".encode()).decode()
        return {"Authorization": f"Basic {cred}"}
    if auth == "bearer" and values.get("token"):
        return {"Authorization": f"Bearer {values['token']}"}
    if auth.startswith("query:"):
        secret = values.get("mcp_key") or values.get("token") or ""
        return {"?" + auth.split(":", 1)[1]: secret} if secret else {}
    return {}


def _node_ports(text: str) -> list[int]:
    m = re.match(r"^\s*(\d{4,5})\s*-\s*(\d{4,5})\s*$", text)
    if not m or int(m.group(1)) > int(m.group(2)):
        raise SetupError("CD: NodePort range must look like 30100-30199")
    return [int(m.group(1)), int(m.group(2))]


def plan(body: dict[str, Any]) -> dict[str, Any]:
    """Check a creation request and work out everything to write. Raises SetupError."""
    template = TEMPLATES.get(body.get("template", ""))
    if not template:
        raise SetupError(f"Unknown template '{body.get('template')}'")
    name = str(body.get("name", "")).strip()
    key = str(body.get("key", "")).strip().upper()
    if len(name) < 2:
        raise SetupError("Project name is required")
    if not KEY_RE.match(key):
        raise SetupError("Project key: 2-16 letters or digits, starting with a letter")
    workspace = body.get("workspace") or "local"
    if workspace not in ("local", "sandbox"):
        raise SetupError("Agent workspaces are 'local' or 'sandbox'")

    fields = _values(template["fields"], body.get("fields") or {}, key, "Project")
    chosen: dict[str, tuple[dict[str, Any], dict[str, str]]] = {}
    given_slots = body.get("slots") or {}
    for slot in template["slots"]:
        pick = given_slots.get(slot["id"]) or {}
        pid = pick.get("provider") or ""
        if not pid:
            if slot["required"]:
                raise SetupError(f"{slot['label']}: pick a tool")
            continue
        provider = next((p for p in slot["providers"] if p["id"] == pid), None)
        if not provider:
            raise SetupError(f"{slot['label']}: unknown tool '{pid}'")
        vals = _values(provider["fields"], pick.get("values") or {}, key, slot["label"])
        if provider.get("environments") is not None:
            # "_environments" travels with the provider's values; the list on the form, else the template's.
            vals["_environments"] = pick.get("environments", provider["environments"])  # type: ignore[assignment]
        chosen[slot["id"]] = (provider, vals)
    for sid, (provider, _) in chosen.items():
        for need_slot, need_provider in (provider.get("requires") or {}).items():
            if chosen.get(need_slot, ({}, {}))[0].get("id") != need_provider:
                raise SetupError(f"{provider['label']} needs {need_provider} as {need_slot.upper()}")
    unknown = set(given_slots) - {s["id"] for s in template["slots"]}
    if unknown:
        raise SetupError(f"This template has no slot {', '.join(sorted(unknown))}")

    by_role = {a["role"]: a for a in template["agents"]}
    agents: list[dict[str, str]] = []
    for a in body.get("agents") or []:
        role = a.get("role", "")
        if role not in by_role:
            raise SetupError(f"This template has no {role or '?'} agent")
        if role in {x["role"] for x in agents}:
            raise SetupError(f"{role} is listed twice")
        agents.append({"role": role, "owner": str(a.get("owner") or "").strip() or f"{role.title()} owner",
                       "email": str(a.get("email") or "").strip()})
    for a in template["agents"]:
        if a["required"] and a["role"] not in {x["role"] for x in agents}:
            raise SetupError(f"The {a['title']} agent is required")
    if not agents:
        raise SetupError("Pick at least one agent")
    if workspace != "sandbox" and SANDBOX_ONLY_ROLES & {a["role"] for a in agents}:
        raise SetupError("The penetration tester runs only in a sandbox workspace: choose sandbox workspaces")

    people = []
    for p in template["people"]:
        given = (body.get("people") or {}).get(p["role"]) or {}
        people.append({**p, "name": str(given.get("name") or "").strip() or p["title"].split(" (")[0],
                       "email": str(given.get("email") or "").strip()})

    envs: list[dict[str, Any]] = []
    if "cd" in chosen:
        cd = chosen["cd"][1]
        try:
            envs = environments.plan_initial({"node_ports": _node_ports(cd["node_ports"]),
                                              "env_url_template": cd["env_url_template"]},
                                             list(cd.get("_environments") or []))
        except environments.EnvError as exc:
            raise SetupError(f"Environments: {exc}") from exc
        except (KeyError, IndexError, ValueError) as exc:
            raise SetupError(f"Environments: {exc}") from exc
        # Approvers are roles of this project: one that is not in it (e.g. PO left out) is dropped.
        roles = {a["role"] for a in agents} | {p["role"] for p in template["people"]}
        for e in envs:
            e["approver_roles"] = [r for r in e["approver_roles"] if r in roles]
            if e["protected"] and not e["approver_roles"]:
                raise SetupError(f"Environments: {e['name']} is protected but nobody in this project may approve "
                                 "its releases")
    scope: list[str] = []
    if "target_url" in fields:
        scope = scope_hosts(fields["target_url"], fields.get("extra_scope", ""))
    return {"template": template, "name": name, "key": key, "description": str(body.get("description") or ""),
            "workspace": workspace, "fields": fields, "chosen": chosen, "agents": agents, "people": people,
            "scope": scope, "environments": envs}


def _project_row(p: dict[str, Any]) -> dict[str, Any]:
    """The projects columns the chosen builtin tools set."""
    key = p["key"]
    row: dict[str, Any] = {
        "jira_mode": "mock", "jira_project_key": key, "jira_status_map_json": json.dumps(DEFAULT_MOCK_STATUS_MAP),
        "git_mode": "none", "deploy_json": "", "template": p["template"]["id"],
        "target_url": p["fields"].get("target_url", ""), "scope_json": json.dumps(p["scope"]),
    }
    for slot, (provider, v) in p["chosen"].items():
        pid = provider["id"]
        if pid == "jira_cloud":
            row.update(jira_mode="cloud", jira_base_url=v["base_url"].rstrip("/"), jira_email=v["email"],
                       jira_api_token=v["api_token"], jira_project_key=v["project_key"].upper(),
                       jira_status_map_json="{}")
        elif pid == "local_git":
            row.update(git_mode="local", git_default_branch=v["default_branch"])
        elif pid == "gitlab":
            row.update(git_mode="gitlab", git_base_url=v["base_url"].rstrip("/"),
                       git_project_path=v["project_path"].strip("/"), git_token=v["token"],
                       git_default_branch=v["default_branch"])
        elif pid in ("platform_ci", "jenkins"):
            row["ci_command"] = v["ci_command"]
    if "jenkins" == p["chosen"].get("ci", ({}, {}))[0].get("id"):
        v = p["chosen"]["ci"][1]
        deploy: dict[str, Any] = {"jenkins_url": v["url"].rstrip("/"), "ci_job": v["ci_job"]}
        if "cd" in p["chosen"]:
            cd = p["chosen"]["cd"][1]
            deploy.update(argocd_url=cd["argocd_url"].rstrip("/"), gitops_repo=cd["gitops_repo"],
                          promote_job=cd["promote_job"], namespace_prefix=cd["namespace_prefix"],
                          env_url_template=cd["env_url_template"], node_ports=_node_ports(cd["node_ports"]),
                          # the names in the GitOps base: Deployment/Service <app_name>, image <image>
                          app_name=p["key"].lower(), image=f"{p['key'].lower()}-app")
        row["deploy_json"] = json.dumps(deploy)
    return row


def _tool_rows(p: dict[str, Any], project_id: str) -> list[dict[str, Any]]:
    rows = []
    secret_keys = {f["key"] for s in p["template"]["slots"] for pr in s["providers"] for f in pr["fields"]
                   if f["kind"] == "secret"}
    for slot, (provider, v) in p["chosen"].items():
        mcp = provider.get("mcp")
        config = {k: val for k, val in v.items() if k not in secret_keys and not k.startswith("_")}
        row = {"id": new_id("ptool"), "project_id": project_id, "slot": slot, "provider": provider["id"],
               "kind": "mcp" if mcp else "builtin", "name": provider["label"], "category": "", "description": "",
               "url": "", "roles_json": "[]", "config_json": json.dumps(config), "headers_json": "{}",
               "allowed_tools_json": "[]", "blocked_tools_json": "[]", "created_at": now_iso()}
        if mcp:
            url = v["url"].rstrip("/") + mcp.get("path", "")
            row.update(name=_fill(mcp["name"], p["key"], v), category=mcp["category"],
                       description=mcp["description"], url=url, roles_json=json.dumps(mcp["roles"]),
                       headers_json=json.dumps(_headers(mcp.get("auth", ""), v)),
                       allowed_tools_json=json.dumps(mcp.get("allowed_tools", [])),
                       blocked_tools_json=json.dumps(mcp.get("blocked_tools", [])))
        rows.append(row)
    return rows


def _workspace_server(conn: sqlite3.Connection, project_id: str, key: str, member_id: str, role: str,
                      mode: str) -> str:
    sid = new_id("srv")
    label = f"{key.lower()}-{role.lower()}"
    if mode == "sandbox":
        from app.services.sandbox import sandbox_name

        host, user, port, work_dir, stack, status = (sandbox_name({"id": sid}), "sandbox", 0, "/workspace/repo",
                                                     "Kata sandbox", "configured")
    else:
        ws = settings.db_file.parent.resolve() / "workspaces" / label
        ws.mkdir(parents=True, exist_ok=True)
        host, user, port, work_dir, stack, status = "127.0.0.1", role.lower(), 22, str(ws), "Local workspace", "online"
    conn.execute(
        """INSERT INTO servers (id, project_id, name, scope, env_tier, owner_member_id, exec_mode, host, port,
                                username, ssh_key_path, docker_container, work_dir, runtime_stack, read_only, status)
           VALUES (?, ?, ?, 'personal', 'personal', ?, ?, ?, ?, ?, '', '', ?, ?, 0, ?)""",
        (sid, project_id, f"ws-{label}", member_id, mode, host, port, user, work_dir, stack, status),
    )
    return sid


def create(body: dict[str, Any]) -> str:
    """Create the project. Returns its id. Raises SetupError."""
    p = plan(body)
    pid = new_id("proj")
    row = _project_row(p)
    with get_conn() as conn:
        if conn.execute("SELECT 1 FROM projects WHERE key = ?", (p["key"],)).fetchone():
            raise SetupError(f"A project with key {p['key']} exists")
        cols = {"id": pid, "name": p["name"], "key": p["key"], "description": p["description"],
                "created_at": now_iso(), **row}
        conn.execute(f"INSERT INTO projects ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                     list(cols.values()))
        domain = f"{p['key'].lower()}.local"
        for person in p["people"]:
            conn.execute("INSERT INTO members (id, project_id, name, email, role, is_maintainer) VALUES (?,?,?,?,?,?)",
                         (new_id("mem"), pid, person["name"], person["email"] or f"{person['role'].lower()}@{domain}",
                          person["role"], int(person.get("maintainer", False))))
        titles = {a["role"]: a["title"] for a in p["template"]["agents"]}
        for a in p["agents"]:
            mid = new_id("mem")
            conn.execute("INSERT INTO members (id, project_id, name, email, role) VALUES (?, ?, ?, ?, ?)",
                         (mid, pid, a["owner"], a["email"] or f"{a['role'].lower()}@{domain}", a["role"]))
            srv = _workspace_server(conn, pid, p["key"], mid, a["role"], p["workspace"])
            conn.execute(
                """INSERT INTO agent_configs (id, project_id, member_id, role, display_name, model, system_prompt,
                                              default_server_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (new_id("ag"), pid, mid, a["role"], f"{titles[a['role']].split(' (')[0]} Agent",
                 settings.llm_default_model, AGENT_PROMPTS[a["role"]], srv),
            )
            if row["jira_mode"] == "mock":
                add_jira_mcp(conn, mid)
        for t in _tool_rows(p, pid):
            conn.execute(f"INSERT INTO project_tools ({', '.join(t)}) VALUES ({', '.join('?' for _ in t)})",
                         list(t.values()))
        conn.execute("INSERT INTO threads (project_id, thread_key, active_role, updated_at) "
                     "VALUES (?, '_project', ?, ?)", (pid, p["agents"][0]["role"], now_iso()))
    if p["environments"]:
        # The overlays go to the GitOps repository (on GitLab: with the project's token, so after the insert). If
        # that fails the project is not made: a project whose pipeline exists only half is worse than none.
        cfg = {**json.loads(row["deploy_json"]), "project_id": pid}
        try:
            environments.write_initial(pid, cfg, p["environments"], "platform")
        except environments.EnvError as exc:
            with get_conn() as conn:
                conn.execute("DELETE FROM projects WHERE id = ?", (pid,))
            raise SetupError(f"Environments: {exc}") from exc
    return pid


# ------------------------------------------------------------------ the project's tools after creation

def _mask(headers: dict[str, str]) -> dict[str, str]:
    return {k: "••••" for k in headers}


def tool_out(r: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": r["id"], "slot": r["slot"], "provider": r["provider"], "kind": r["kind"], "name": r["name"],
        "category": r["category"], "description": r["description"], "url": r["url"],
        "roles": json.loads(r["roles_json"]), "config": json.loads(r["config_json"]),
        "has_credentials": bool(json.loads(r["headers_json"] or "{}")),
        "headers": _mask(json.loads(r["headers_json"] or "{}")),
        "discovered_tools": json.loads(r["discovered_tools_json"]),
        "allowed_tools": json.loads(r["allowed_tools_json"]), "blocked_tools": json.loads(r["blocked_tools_json"]),
    }


def list_tools(project_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM project_tools WHERE project_id = ? ORDER BY created_at, slot",
                            (project_id,)).fetchall()
    return [tool_out(r) for r in rows]


def mcps_for_role(conn: sqlite3.Connection, project_id: str, role: str) -> list[dict[str, Any]]:
    """The project's MCP tools an agent of this role gets, in the shape agent_runner uses."""
    out = []
    for r in conn.execute("SELECT * FROM project_tools WHERE project_id = ? AND kind = 'mcp'", (project_id,)):
        if role not in json.loads(r["roles_json"]):
            continue
        out.append({
            "id": r["id"], "name": r["name"], "url": r["url"],
            "headers": json.loads(r["headers_json"] or "{}"),
            "discovered_tools": json.loads(r["discovered_tools_json"]),
            "allowed_tools": json.loads(r["allowed_tools_json"]),
            "blocked_tools": json.loads(r["blocked_tools_json"]),
            "tool_schemas": json.loads(r["tool_schemas_json"]),
        })
    return out


def set_credentials(project_id: str, tool_id: str, values: dict[str, str]) -> dict[str, Any]:
    """Renew a tool's credentials. The tool itself (provider, URL, roles) stays as it was created."""
    with get_conn() as conn:
        r = conn.execute("SELECT * FROM project_tools WHERE id = ? AND project_id = ?",
                         (tool_id, project_id)).fetchone()
        if not r:
            raise LookupError("No such tool in this project")
        template = TEMPLATES.get(conn.execute("SELECT template FROM projects WHERE id = ?",
                                              (project_id,)).fetchone()[0])
        slot = next((s for s in (template or {}).get("slots", []) if s["id"] == r["slot"]), None)
        provider = next((p for p in (slot or {}).get("providers", []) if p["id"] == r["provider"]), None)
        if not provider or r["kind"] != "mcp":
            raise SetupError("This tool's credentials are set in its own settings page")
        cfg = json.loads(r["config_json"])
        headers = _headers(provider["mcp"].get("auth", ""), {**cfg, **{k: str(v) for k, v in values.items()}})
        if not headers:
            raise SetupError("Fill in the credentials")
        conn.execute("UPDATE project_tools SET headers_json = ? WHERE id = ?", (json.dumps(headers), tool_id))
        return tool_out(conn.execute("SELECT * FROM project_tools WHERE id = ?", (tool_id,)).fetchone())


async def discover(project_id: str, tool_id: str) -> dict[str, Any]:
    with get_conn() as conn:
        r = conn.execute("SELECT * FROM project_tools WHERE id = ? AND project_id = ? AND kind = 'mcp'",
                         (tool_id, project_id)).fetchone()
    if not r:
        raise LookupError("No such MCP tool in this project")
    ok, tools, detail = await discover_mcp_tools(r["url"], json.loads(r["headers_json"] or "{}"))
    if ok:
        with get_conn() as conn:
            conn.execute("UPDATE project_tools SET discovered_tools_json = ?, tool_schemas_json = ? WHERE id = ?",
                         (json.dumps([t["name"] for t in tools]), json.dumps(tools), tool_id))
    return {"ok": ok, "tools": [t["name"] for t in tools], "detail": detail}


async def discover_all(project_id: str) -> None:
    """After creation: list each MCP tool's functions, best effort (a server that is down is listed later)."""
    ids = [t["id"] for t in list_tools(project_id) if t["kind"] == "mcp"]
    await asyncio.gather(*(discover(project_id, i) for i in ids), return_exceptions=True)
