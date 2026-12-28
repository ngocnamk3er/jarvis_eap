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
from typing import Any
from urllib.parse import urlparse

from app.config import settings
from app.db import DEFAULT_MOCK_STATUS_MAP, Conn, Row, add_jira_mcp, get_conn, new_id, now_iso
from app.project_templates import AGENT_PROMPTS, TEMPLATES
from app.services import environments, pipeline, repo_setup, starter
from app.services.mcp_client import discover_mcp_tools

KEY_RE = re.compile(r"^[A-Z][A-Z0-9]{1,15}$")
HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")


class SetupError(ValueError):
    """The request cannot become a project; the message says which field and why."""


def _fill(text: str, key: str, values: dict[str, str] | None = None) -> str:
    out = text.replace("{key}", key.lower()).replace("{KEY}", key.upper())
    for k, v in (values or {}).items():
        out = out.replace("{" + k + "}", v)
    return out


def _asked(fields: list[dict[str, Any]], picks: dict[str, str]) -> list[dict[str, Any]]:
    """The fields the form asks for, given the provider picked in each slot (skip_when)."""
    return [f for f in fields if not any(picks.get(s) == pid for s, pid in (f.get("skip_when") or {}).items())]


def _new_repos(key: str, chosen: dict[str, Any]) -> None:
    """With "GitLab: create new repositories" the paths are known before anything is made: fill them in."""
    if chosen.get("vcs", ({}, {}))[0].get("id") != "gitlab_new":
        return
    v = chosen["vcs"][1]
    p = repo_setup.paths(v["base_url"], v.get("parent_group") or "", key)
    v.update(project_path=p["code"], token=v.get("token", ""))
    if "cd" in chosen:
        chosen["cd"][1]["gitops_repo"] = p["gitops_repo"]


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

    fields = _values(template["fields"], body.get("fields") or {}, key, "Project")
    chosen: dict[str, tuple[dict[str, Any], dict[str, str]]] = {}
    given_slots = body.get("slots") or {}
    picks = {sid: str((pick or {}).get("provider") or "") for sid, pick in given_slots.items()}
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
        vals = _values(_asked(provider["fields"], picks), pick.get("values") or {}, key, slot["label"])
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
    try:
        repo_setup.check_parent(chosen.get("vcs", ({}, {}))[1].get("parent_group") or "")
    except repo_setup.RepoSetupError as exc:
        raise SetupError(f"Version control: {exc}") from exc
    _new_repos(key, chosen)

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

    people = []
    for p in template["people"]:
        given = (body.get("people") or {}).get(p["role"]) or {}
        people.append({**p, "name": str(given.get("name") or "").strip() or p["title"].split(" (")[0],
                       "email": str(given.get("email") or "").strip()})

    envs: list[dict[str, Any]] = []
    if "cd" in chosen:
        cd = chosen["cd"][1]
        if "bind_address" in cd and not re.match(r"^\d{1,3}(\.\d{1,3}){3}$", cd["bind_address"]):
            raise SetupError("CD: Publish the ports on: an IPv4 address such as 0.0.0.0 or 127.0.0.1")
        try:
            envs = environments.plan_initial({"node_ports": _node_ports(cd["node_ports"]),
                                              "env_url_template": cd["env_url_template"]},
                                             list(cd.get("_environments") or []))
        except environments.EnvError as exc:
            raise SetupError(f"Environments: {exc}") from exc
        except (KeyError, IndexError, ValueError) as exc:
            raise SetupError(f"Environments: {exc}") from exc
        if chosen["cd"][0].get("replicas") is False:  # Docker: one container per environment
            for e in envs:
                e["replicas"] = 1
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
            "fields": fields, "chosen": chosen, "agents": agents, "people": people,
            "scope": scope, "environments": envs, "pipeline": _plan_pipeline(template, key, chosen, body)}


def _plan_pipeline(template: dict[str, Any], key: str, chosen: dict[str, Any], body: dict[str, Any]
                   ) -> dict[str, Any] | None:
    """The pipeline to make with the project (services/pipeline.py): its context and any Jenkinsfile edited by hand."""
    spec = template.get("pipeline")
    if not spec or any(chosen.get(s, ({}, {}))[0].get("id") != pid for s, pid in spec["requires"].items()):
        return None
    given = body.get("pipeline") or {}
    has_cd = "cd" in chosen
    picks = {sid: prov["id"] for sid, (prov, _) in chosen.items()}
    fields = _asked([f for f in spec["fields"] if has_cd or not f.get("cd_only")], picks)
    values = _values(fields, given.get("values") or {}, key, "Pipeline")
    try:
        ctx = pipeline.context(key, chosen["vcs"][1], _ci_values(chosen), _cd_values(chosen), values)
    except pipeline.PipelineError as exc:
        raise SetupError(f"Pipeline: {exc}") from exc
    known = set(pipeline.render(ctx))
    edited = {path: str(text) for path, text in (given.get("files") or {}).items() if str(text).strip()}
    if set(edited) - known:
        raise SetupError(f"Pipeline: there is no file {', '.join(sorted(set(edited) - known))} to edit")
    return {"ctx": ctx, "files": edited}


def _ci_values(chosen: dict[str, Any]) -> dict[str, str]:
    """The CI tool's values for the pipeline, with which tool it is ("kind": builtin | jenkins)."""
    provider, values = chosen["ci"]
    return {**values, "kind": provider["id"]}


def _cd_values(chosen: dict[str, Any]) -> dict[str, str] | None:
    """The CD tool's values for the pipeline, with which tool it is ("kind": argocd | docker)."""
    if "cd" not in chosen:
        return None
    provider, values = chosen["cd"]
    return {**values, "kind": provider["id"]}


def pipeline_files(cfg: dict[str, Any]) -> dict[str, str]:
    """The Jenkinsfiles of a project's pipeline: as generated, with the ones edited by hand on the form."""
    spec = cfg.get("pipeline") or {}
    return {**pipeline.render(spec["ctx"]), **(spec.get("files") or {})} if spec.get("ctx") else {}


def adopt_pipeline(project_id: str, given: dict[str, Any]) -> dict[str, Any]:
    """Give a project made before the generated pipeline (GitLab + Jenkins, maybe ArgoCD) one: the same fields as the
    form's Pipeline step (`values`, and Jenkinsfiles edited by hand in `files`). Stores it on the project; the
    Jenkins jobs and the merge request are made by setup_run.start_pipeline. Its existing GitOps base stays."""
    from app.project_templates import DEV_TEMPLATE

    with get_conn() as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if not row:
        raise LookupError("Project not found")
    project = dict(row)
    cfg = json.loads(project["deploy_json"]) if project.get("deploy_json") else {}
    if project["git_mode"] != "gitlab" or not cfg.get("jenkins_url") or not cfg.get("ci_job"):
        raise SetupError("The generated pipeline needs a project on GitLab with Jenkins")
    key = project["key"]
    vcs = {"base_url": project["git_base_url"], "project_path": project["git_project_path"],
           "token": project["git_token"], "default_branch": project["git_default_branch"] or "main"}
    ci = {"url": cfg["jenkins_url"], "ci_job": cfg["ci_job"]}
    cd = {"gitops_repo": cfg["gitops_repo"], "promote_job": cfg["promote_job"],
          "kind": cfg.get("cd") or "argocd"} if cfg.get("gitops_repo") else None
    fields = _asked([f for f in DEV_TEMPLATE["pipeline"]["fields"] if cd or not f.get("cd_only")],
                    {"cd": cd["kind"]} if cd else {})
    values = _values(fields, given.get("values") or {}, key, "Pipeline")
    try:
        ctx = pipeline.context(key, vcs, ci, cd, values)
    except pipeline.PipelineError as exc:
        raise SetupError(f"Pipeline: {exc}") from exc
    # the names already in its GitOps base
    ctx.update(app_name=cfg.get("app_name") or ctx["app_name"], image=cfg.get("image") or ctx["image"])
    edited = {path: str(text) for path, text in (given.get("files") or {}).items() if str(text).strip()}
    if set(edited) - set(pipeline.render(ctx)):
        raise SetupError(f"Pipeline: there is no file {', '.join(sorted(set(edited) - set(pipeline.render(ctx))))}")
    cfg.update(mr_job=ctx["mr_job"], pipeline={"ctx": ctx, "files": edited})
    if ctx["has_cd"]:
        cfg["image_registry"] = ctx["registry_pull"]
    with get_conn() as conn:
        conn.execute("UPDATE projects SET deploy_json = ? WHERE id = ?", (json.dumps(cfg), project_id))
    return ctx


def _lenient(template: dict[str, Any], body: dict[str, Any], key: str) -> tuple[dict[str, Any], dict[str, str]]:
    """The tools picked so far on an unfinished form, with defaults (and placeholders for what is still empty)."""
    chosen: dict[str, Any] = {}
    for slot in template["slots"]:
        pick = (body.get("slots") or {}).get(slot["id"]) or {}
        provider = next((p for p in slot["providers"] if p["id"] == pick.get("provider")), None)
        if provider:
            given = pick.get("values") or {}
            chosen[slot["id"]] = (provider, {f["key"]: str(given.get(f["key"]) or "").strip()
                                             or _fill(f["default"], key) or f"<{f['label']}>"
                                             for f in provider["fields"]})
    if chosen.get("vcs", ({}, {}))[0].get("id") == "gitlab_new":
        v = chosen["vcs"][1]
        if v.get("parent_group", "").startswith("<"):
            v["parent_group"] = ""  # empty: a top-level group
        _new_repos(key, chosen)
    spec = template.get("pipeline") or {"fields": []}
    given = (body.get("pipeline") or {}).get("values") or {}
    values = {f["key"]: str(given.get(f["key"]) or "").strip() or _fill(f["default"], key) for f in spec["fields"]}
    return chosen, values


def preview_pipeline(body: dict[str, Any]) -> dict[str, Any]:
    """What the pipeline step of the form shows: the files and jobs this request would make (no checks of the
    fields beyond what the files need)."""
    template = TEMPLATES.get(body.get("template", ""))
    key = str(body.get("key") or "").strip().upper() or "KEY"
    if not template or not template.get("pipeline"):
        return {"files": [], "jobs": [], "error": "This template has no pipeline"}
    chosen, values = _lenient(template, body, key)
    if "ci" not in chosen or "vcs" not in chosen:
        return {"files": [], "jobs": [], "error": "Pick GitLab and a CI tool on the Tools step first"}
    try:
        ctx = pipeline.context(key, chosen["vcs"][1], _ci_values(chosen), _cd_values(chosen), values)
    except pipeline.PipelineError as exc:
        return {"files": [], "jobs": [], "error": str(exc)}
    files = [{"path": path, "repo": ctx["app_path"], "content": text} for path, text in pipeline.render(ctx).items()]
    if ctx["has_cd"]:
        files += [{"path": path, "repo": ctx["deploy_path"], "content": text, "if_missing": True}
                  for path, text in pipeline.gitops_base(ctx).items()]
    return {"files": files, "jobs": pipeline.jobs(ctx), "ci": ctx["ci_kind"],
            "credential": "" if pipeline.is_builtin(ctx) else ctx["credential_id"],
            "branch": pipeline.PIPELINE_BRANCH, "error": None}


async def check_tools(body: dict[str, Any]) -> list[dict[str, Any]]:
    """Try the GitLab and Jenkins credentials on the form before anything is made. One line per check."""
    from app.services.code_host import CodeHostError, RestGitLab

    template = TEMPLATES.get(body.get("template", ""))
    key = str(body.get("key") or "").strip().upper() or "KEY"
    if not template:
        return [{"name": "Template", "ok": False, "detail": "Pick a template"}]
    chosen, values = _lenient(template, body, key)
    out: list[dict[str, Any]] = []
    if chosen.get("vcs", ({}, {}))[0].get("id") == "gitlab_new":
        v = chosen["vcs"][1]
        try:
            line = await repo_setup.check(v["base_url"], v["setup_token"], v.get("parent_group") or "", key)
            out.append({"name": "GitLab", "ok": True, "detail": line})
        except repo_setup.RepoSetupError as exc:
            out.append({"name": "GitLab", "ok": False, "detail": str(exc)})
    elif "vcs" in chosen:
        v = chosen["vcs"][1]
        fake = {"id": "", "git_base_url": v["base_url"], "git_project_path": v["project_path"], "git_token": v["token"],
                "git_default_branch": v["default_branch"]}
        try:
            host = RestGitLab(fake)
            who = await host.whoami()
            sha = await host.branch_sha(host.default_branch)
            out.append({"name": "GitLab", "ok": True, "detail": who + ("" if sha else
                        f"; no {host.default_branch} branch yet (the pipeline becomes its first commit)")})
        except CodeHostError as exc:
            out.append({"name": "GitLab", "ok": False, "detail": str(exc)})
        if "cd" in chosen:
            repo = chosen["cd"][1]["gitops_repo"].removesuffix(".git").rstrip("/")
            base = v["base_url"].rstrip("/")
            try:
                if not repo.startswith(base + "/"):
                    raise CodeHostError(f"not on {base}")
                deploy = RestGitLab({**fake, "git_project_path": repo[len(base) + 1:]})
                out.append({"name": "GitOps repository", "ok": True, "detail": await deploy.whoami()})
            except CodeHostError as exc:
                out.append({"name": "GitOps repository", "ok": False, "detail": str(exc)})
    if chosen.get("cd", ({}, {}))[0].get("id") == "argocd" and chosen["cd"][1].get("token"):
        from app.services import argocd

        cd = chosen["cd"][1]
        try:
            line = await argocd.check(cd["argocd_url"], _headers("bearer", cd)["Authorization"], key.lower())
            out.append({"name": "ArgoCD", "ok": True, "detail": line})
        except argocd.ArgoError as exc:
            out.append({"name": "ArgoCD", "ok": False, "detail": str(exc)})
    if chosen.get("cd", ({}, {}))[0].get("id") == "docker" or chosen.get("ci", ({}, {}))[0].get("id") == "builtin":
        from app.services import docker_cd

        try:
            out.append({"name": "Docker", "ok": True, "detail": await docker_cd.check()})
        except docker_cd.DockerError as exc:
            out.append({"name": "Docker", "ok": False, "detail": str(exc)})
    if chosen.get("ci", ({}, {}))[0].get("id") == "jenkins":
        v = chosen["ci"][1]
        auth = _headers("basic", v).get("Authorization", "")
        try:
            who = await pipeline.check_jenkins(v["url"].rstrip("/"), auth)
            names = [values.get("mr_job") or "", v["ci_job"]] + ([chosen["cd"][1]["promote_job"]] if "cd" in chosen else [])
            there = [n for n in names if n and await pipeline.job_exists(v["url"].rstrip("/"), auth, n)]
            out.append({"name": "Jenkins", "ok": True, "detail": f"signed in as {who}" + (
                f"; {', '.join(there)} already exist and will be replaced" if there else "")})
        except pipeline.PipelineError as exc:
            out.append({"name": "Jenkins", "ok": False, "detail": str(exc)})
    return out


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
        elif pid in ("gitlab", "gitlab_new"):
            row.update(git_mode="gitlab", git_base_url=v["base_url"].rstrip("/"),
                       git_project_path=v["project_path"].strip("/"), git_token=v["token"],
                       git_default_branch=v["default_branch"])
    ci_kind = p["chosen"].get("ci", ({}, {}))[0].get("id")
    if ci_kind in ("jenkins", "builtin"):
        v = p["chosen"]["ci"][1]
        deploy: dict[str, Any] = {"ci": ci_kind}
        if ci_kind == "jenkins":
            deploy.update(jenkins_url=v["url"].rstrip("/"), ci_job=v["ci_job"])
        if "cd" in p["chosen"]:
            kind, cd = p["chosen"]["cd"][0]["id"], p["chosen"]["cd"][1]
            deploy.update(cd=kind, gitops_repo=cd["gitops_repo"], promote_job=cd.get("promote_job", ""),
                          env_url_template=cd["env_url_template"], node_ports=_node_ports(cd["node_ports"]),
                          # the names in the GitOps base: Deployment/Service <app_name>, image <image>
                          app_name=p["key"].lower(), image=f"{p['key'].lower()}-app")
            if kind == "docker":  # services/docker_cd.py runs the containers
                deploy.update(namespace_prefix="", bind_address=cd["bind_address"])
            else:
                deploy.update(argocd_url=cd["argocd_url"].rstrip("/"), namespace_prefix=cd["namespace_prefix"],
                              argocd_gitlab_url=(cd.get("argocd_gitlab_url") or "").rstrip("/"))
        if p.get("pipeline"):
            ctx = p["pipeline"]["ctx"]
            deploy.update(mr_job=ctx["mr_job"], pipeline=p["pipeline"])
            if ctx["has_cd"]:
                deploy["image_registry"] = ctx["registry_pull"]
        row["deploy_json"] = json.dumps(deploy)
    return row


def _tool_rows(p: dict[str, Any], project_id: str) -> list[dict[str, Any]]:
    rows = []
    secret_keys = {f["key"] for s in p["template"]["slots"] for pr in s["providers"] for f in pr["fields"]
                   if f["kind"] == "secret"}
    for slot, (provider, v) in p["chosen"].items():
        mcp = provider.get("mcp")
        config = {k: val for k, val in v.items() if k not in secret_keys and not k.startswith("_")}
        auth = (mcp or provider).get("auth", "")  # a builtin tool with a token (ArgoCD) keeps it like an MCP's
        row = {"id": new_id("ptool"), "project_id": project_id, "slot": slot, "provider": provider["id"],
               "kind": "mcp" if mcp else "builtin", "name": provider["label"], "category": "", "description": "",
               "url": "", "roles_json": "[]", "config_json": json.dumps(config), "headers_json": "{}",
               "allowed_tools_json": "[]", "blocked_tools_json": "[]", "created_at": now_iso()}
        if auth and not mcp:
            row["headers_json"] = json.dumps(_headers(auth, v))
        if mcp:
            url = v["url"].rstrip("/") + mcp.get("path", "")
            row.update(name=_fill(mcp["name"], p["key"], v), category=mcp["category"],
                       description=mcp["description"], url=url, roles_json=json.dumps(mcp["roles"]),
                       headers_json=json.dumps(_headers(mcp.get("auth", ""), v)),
                       allowed_tools_json=json.dumps(mcp.get("allowed_tools", [])),
                       blocked_tools_json=json.dumps(mcp.get("blocked_tools", [])))
        rows.append(row)
    return rows


def workspace_server(conn: Conn, project_id: str, name: str, member_id: str) -> str:
    """The member's sandbox (a pod in the cluster, created when the project's workspaces start). Agents run nowhere
    else."""
    from app.services.sandbox import sandbox_name

    sid = new_id("srv")
    conn.execute(
        """INSERT INTO servers (id, project_id, name, scope, env_tier, owner_member_id, exec_mode, host, port,
                                username, ssh_key_path, docker_container, work_dir, runtime_stack, read_only, status)
           VALUES (?, ?, ?, 'personal', 'personal', ?, 'sandbox', ?, 0, 'sandbox', '', '', '/workspace/repo',
                   'Sandbox', 0, 'configured')""",
        (sid, project_id, name, member_id, sandbox_name({"id": sid})),
    )
    return sid


async def make_repositories(body: dict[str, Any]) -> tuple[str, str] | None:
    """With "GitLab: create new repositories": check the request, then make the group, the repositories (the code one
    with the starter app) and the project's Developer token. Returns (token, what was done), None for repositories
    made by hand. Raises SetupError; nothing of the project is written yet."""
    p = plan(body)
    if p["chosen"].get("vcs", ({}, {}))[0].get("id") != "gitlab_new":
        return None
    with get_conn() as conn:
        if conn.execute("SELECT 1 FROM projects WHERE key = ?", (p["key"],)).fetchone():
            raise SetupError(f"A project with key {p['key']} exists")
    v = p["chosen"]["vcs"][1]
    ctx = (p.get("pipeline") or {}).get("ctx") or {}
    code = starter.files(p["name"], p["key"], ctx.get("app_port") or 8080, ctx.get("health_path") or "/health",
                         ctx.get("ci_kind") or "jenkins")
    try:
        made = await repo_setup.provision(v["base_url"], v["setup_token"], v.get("parent_group") or "", p["key"],
                                          p["name"], v["default_branch"] or "main", code,
                                          {"README.md": starter.gitops_readme(
                                              p["name"], p["key"], p["chosen"].get("cd", ({"id": ""}, {}))[0]["id"])})
    except repo_setup.RepoSetupError as exc:
        raise SetupError(f"GitLab: {exc}") from exc
    return made["token"], made["detail"]


def create(body: dict[str, Any], git_token: str | None = None) -> str:
    """Create the project. Returns its id. Raises SetupError. git_token: the Developer token of repositories the
    platform has just made (make_repositories)."""
    p = plan(body)
    if git_token is not None:
        p["chosen"]["vcs"][1]["token"] = git_token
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
            srv = workspace_server(conn, pid, f"ws-{p['key'].lower()}-{a['role'].lower()}", mid)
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
        base = pipeline.gitops_base(p["pipeline"]["ctx"]) if p.get("pipeline") else None
        try:
            environments.write_initial(pid, cfg, p["environments"], "platform", base=base)
        except environments.EnvError as exc:
            with get_conn() as conn:
                conn.execute("DELETE FROM projects WHERE id = ?", (pid,))
            raise SetupError(f"Environments: {exc}") from exc
    return pid


# ------------------------------------------------------------------ the project's tools after creation

def _mask(headers: dict[str, str]) -> dict[str, str]:
    return {k: "••••" for k in headers}


def tool_out(r: Row) -> dict[str, Any]:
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


def mcps_for_role(conn: Conn, project_id: str, role: str) -> list[dict[str, Any]]:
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
        auth = (provider.get("mcp") or provider).get("auth", "") if provider else ""
        if not auth:
            raise SetupError("This tool's credentials are set in its own settings page")
        cfg = json.loads(r["config_json"])
        headers = _headers(auth, {**cfg, **{k: str(v) for k, v in values.items()}})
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
