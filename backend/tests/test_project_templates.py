from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path):
    from app.config import settings

    settings.database_path = str(tmp_path / "test_platform.db")
    settings.llm_api_key = ""
    settings.start_workspaces_on_create = False  # no clones or sandboxes from the API tests
    from app.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture()
def gitops(tmp_path: Path) -> Path:
    """A bare GitOps repository with a main branch, as Jenkins and ArgoCD expect."""
    bare = tmp_path / "shop-deploy.git"
    work = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    (work / "README.md").write_text("gitops\n")
    for cmd in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "seed"],
                ["push", "-q", str(bare), "main"]):
        subprocess.run(["git", "-C", str(work), *cmd], check=True)
    DEV_BODY["slots"]["cd"]["values"]["gitops_repo"] = str(bare)
    return bare


DEV_BODY = {
    "template": "dev", "name": "Shop", "key": "SHOP",
    "slots": {
        "ticket": {"provider": "jira_mock"},
        "vcs": {"provider": "gitlab", "values": {"base_url": "http://127.0.0.1:9", "project_path": "shop/shop-demo",
                                                 "token": "glpat-secret"}},
        "ci": {"provider": "jenkins", "values": {"username": "bot", "api_token": "jk-secret"}},
        "cd": {"provider": "argocd", "values": {"argocd_url": "https://argo.local", "gitops_repo": "data/remotes/shop.git",
                                                 "env_url_template": "http://10.0.0.1:{node_port}"}},
    },
    "agents": [{"role": r} for r in ("BA", "DEV", "REVIEWER", "TESTER", "DEVOPS")],
}

PV_BODY = {
    "template": "pv", "name": "Shop verification", "key": "SHOPV",
    "fields": {"target_url": "https://shop.example.com/login", "extra_scope": "api.example.com"},
    "slots": {"ticket": {"provider": "jira_mock"}, "browser": {"provider": "playwright"}},
    "agents": [{"role": "TESTER"}, {"role": "PENTEST"}],
}


def test_templates_are_listed_without_mcp_wiring(client):
    ts = {t["id"]: t for t in client.get("/api/projects/templates").json()}
    assert set(ts) == {"dev", "pv"}
    slots = {s["id"]: s for s in ts["dev"]["slots"]}
    assert [p["id"] for p in slots["vcs"]["providers"]] == ["gitlab"]  # no repository kept by the platform
    assert [p["id"] for p in slots["ci"]["providers"]] == ["jenkins"]
    jenkins = slots["ci"]["providers"][0]
    assert jenkins["type"] == "mcp" and "mcp" not in jenkins and jenkins["roles"] == ["DEVOPS", "REVIEWER"]
    assert ts["pv"]["fields"][0]["key"] == "target_url"


def test_dev_project_from_template(client, gitops):
    res = client.post("/api/projects/from-template", json=DEV_BODY)
    assert res.status_code == 200, res.text
    proj = res.json()
    assert proj["template"] == "dev" and proj["git_mode"] == "gitlab" and proj["key"] == "SHOP"

    members = client.get(f"/api/projects/{proj['id']}/members").json()
    assert sorted(m["role"] for m in members) == ["BA", "DEV", "DEVOPS", "REVIEWER", "TECH_LEAD", "TESTER"]
    assert next(m for m in members if m["role"] == "TECH_LEAD")["is_maintainer"] is True
    agents = client.get(f"/api/agents?project_id={proj['id']}").json()
    assert sorted(a["role"] for a in agents) == ["BA", "DEV", "DEVOPS", "REVIEWER", "TESTER"]

    tools = {t["slot"]: t for t in client.get(f"/api/projects/{proj['id']}/tools").json()}
    assert set(tools) == {"ticket", "vcs", "ci", "cd"}
    jenkins = tools["ci"]
    assert jenkins["kind"] == "mcp" and jenkins["url"] == "http://localhost:8080/mcp-server/mcp"
    assert jenkins["roles"] == ["DEVOPS", "REVIEWER"] and jenkins["has_credentials"]
    assert "jk-secret" not in json.dumps(tools) and "api_token" not in jenkins["config"]
    assert jenkins["config"]["ci_job"] == "shop-ci"

    from app.db import get_conn
    from app.services import deploy

    with get_conn() as conn:
        cfg = json.loads(conn.execute("SELECT deploy_json FROM projects WHERE id = ?", (proj["id"],)).fetchone()[0])
    assert cfg["ci_job"] == "shop-ci" and cfg["promote_job"] == "shop-promote" and cfg["node_ports"] == [30100, 30199]
    assert cfg["app_name"] == "shop" and cfg["image"] == "shop-app"
    assert deploy.jenkins_auth(proj["id"]).startswith("Basic ")


def test_project_tools_reach_the_right_agents(client, gitops):
    proj = client.post("/api/projects/from-template", json=DEV_BODY).json()
    from app.db import get_conn
    from app.services.project_setup import mcps_for_role

    with get_conn() as conn:
        assert [m["name"] for m in mcps_for_role(conn, proj["id"], "DEVOPS")] == ["Jenkins MCP"]
        assert mcps_for_role(conn, proj["id"], "DEV") == []


def test_tools_are_fixed_after_creation(client, gitops):
    proj = client.post("/api/projects/from-template", json=DEV_BODY).json()
    pid = proj["id"]
    assert client.put(f"/api/projects/{pid}/code", json={"git_base_url": "http://other:9"}).status_code == 409
    assert client.put(f"/api/projects/{pid}/jira", json={"jira_mode": "cloud"}).status_code == 409
    # Saving the same values (what a settings form sends back) and renewing a secret still work.
    assert client.put(f"/api/projects/{pid}/code", json={"git_mode": "gitlab", "git_token": "glpat-new"}).status_code == 200
    assert client.put(f"/api/projects/{pid}/jira", json={"jira_mode": "mock"}).status_code == 200

    dev = next(m for m in client.get(f"/api/projects/{pid}/members").json() if m["role"] == "DEV")
    mcp = client.get(f"/api/mcps?member_id={dev['id']}").json()[0]  # its mock Jira MCP
    assert client.post("/api/mcps", json={"member_id": dev["id"], "name": "X", "category": "c", "url": ""}).status_code == 409
    assert client.patch(f"/api/mcps/{mcp['id']}", json={"enabled": False}).status_code == 409
    assert client.delete(f"/api/mcps/{mcp['id']}").status_code == 409

    jenkins = next(t for t in client.get(f"/api/projects/{pid}/tools").json() if t["slot"] == "ci")
    res = client.put(f"/api/projects/{pid}/tools/{jenkins['id']}/credentials",
                     json={"values": {"username": "bot2", "api_token": "new"}})
    assert res.status_code == 200 and res.json()["url"] == jenkins["url"]


def test_older_projects_keep_their_mcps_editable(client):
    from tests.demo_seed import seed_demo_project

    seed_demo_project()  # made before templates
    pid = client.get("/api/projects").json()[0]["id"]
    member = client.get(f"/api/projects/{pid}/members").json()[0]
    assert client.post("/api/mcps", json={"member_id": member["id"], "name": "X", "category": "c", "url": ""}).status_code == 200


def test_pv_project_has_a_target_and_scope_and_no_repository(client):
    res = client.post("/api/projects/from-template", json=PV_BODY)
    assert res.status_code == 200, res.text
    proj = res.json()
    assert proj["git_mode"] == "none" and proj["target_url"] == "https://shop.example.com/login"
    assert proj["scope"] == ["shop.example.com", "api.example.com"]
    servers = client.get(f"/api/servers?project_id={proj['id']}").json()
    assert {s["exec_mode"] for s in servers} == {"sandbox"}
    assert client.get(f"/api/projects/{proj['id']}/code/merge-requests").status_code in (400, 404)
    assert client.get(f"/api/projects/{proj['id']}/spec").status_code == 404
    tools = {t["slot"]: t for t in client.get(f"/api/projects/{proj['id']}/tools").json()}
    assert tools["browser"]["roles"] == ["TESTER", "PENTEST"]
    assert "browser_run_code_unsafe" in tools["browser"]["blocked_tools"]


@pytest.mark.parametrize("change, error", [
    ({"template": "nope"}, "Unknown template"),
    ({"key": "1X"}, "Project key"),
    ({"fields": {"target_url": "ftp://x"}}, "http(s) URL"),
    ({"fields": {}}, "Product link is required"),
    ({"agents": [{"role": "PENTEST"}]}, "Tester (functional verification) agent is required"),
    ({"agents": [{"role": "TESTER"}, {"role": "DEV"}]}, "no DEV agent"),
    ({"slots": {"ticket": {"provider": "jira_mock"}}}, "Browser: pick a tool"),
    ({"fields": {"target_url": "https://a.com", "extra_scope": "bad host!"}}, "not a host name"),
])
def test_pv_request_is_checked(client, change, error):
    res = client.post("/api/projects/from-template", json={**PV_BODY, **change})
    assert res.status_code in (400, 422) and error in res.text, res.text


def test_ci_is_required_and_keys_are_unique(client, gitops):
    body = {**DEV_BODY, "slots": {k: v for k, v in DEV_BODY["slots"].items() if k != "ci"}}
    res = client.post("/api/projects/from-template", json=body)
    assert res.status_code == 400 and "CI" in res.text, res.text
    assert client.post("/api/projects/from-template", json=DEV_BODY).status_code == 200
    res = client.post("/api/projects/from-template", json=DEV_BODY)
    assert res.status_code == 400 and "exists" in res.text


def test_scope_guard():
    from app.services.agent_runner import TurnContext, out_of_scope
    from app.services.project_setup import in_scope

    assert in_scope("https://api.shop.example.com/x", ["shop.example.com"])
    assert not in_scope("https://shop.example.com.evil.io/", ["shop.example.com"])
    ctx = TurnContext(jira=None, jira_key="", server=None, scope=["shop.example.com"])
    assert out_of_scope(ctx, "curl -s https://shop.example.com/a && curl http://169.254.169.254/") == [
        "http://169.254.169.254/"]
    assert out_of_scope(TurnContext(jira=None, jira_key="", server=None), "curl http://anything") == []


def test_blocked_tools_are_not_offered_or_called():
    import asyncio

    from app.services.agent_runner import TurnContext, _execute_tool, mcp_function_specs

    mcp = {"id": "t", "name": "Playwright MCP", "url": "http://x", "headers": {}, "discovered_tools": [],
           "allowed_tools": [], "blocked_tools": ["browser_run_code_unsafe"],
           "tool_schemas": [{"name": "browser_navigate", "inputSchema": {"type": "object"}},
                            {"name": "browser_run_code_unsafe", "inputSchema": {"type": "object"}}]}
    names = [f["function"]["name"] for f in mcp_function_specs([mcp])]
    assert names == ["playwright__browser_navigate"]
    ctx = TurnContext(jira=None, jira_key="", server=None, enabled_mcps=[mcp], scope=["shop.example.com"])
    ok, _, out = asyncio.run(_execute_tool("playwright__browser_run_code_unsafe", {}, ctx))
    assert not ok and "not allowed" in out
    ok, summary, _ = asyncio.run(_execute_tool("playwright__browser_navigate", {"url": "https://evil.io"}, ctx))
    assert not ok and "out of scope" in summary


def test_remote_gitops_uses_the_project_token_and_hides_it(client):
    proj = client.post("/api/projects/from-template", json={
        **DEV_BODY, "slots": {**DEV_BODY["slots"],
                              "vcs": {"provider": "gitlab", "values": {"base_url": "http://127.0.0.1:9", "project_path": "root/shop",
                                                                       "token": "glpat-secret"}},
                              "cd": {"provider": "argocd", "values": {
                                  "argocd_url": "https://argo.local", "gitops_repo": "http://127.0.0.1:9/root/shop-deploy.git",
                                  "env_url_template": "http://10.0.0.1:{node_port}"}, "environments": []}}}).json()
    from app.services import environments
    from app.services.deploy import deploy_config
    from app.api.workspace import _load_project

    cfg = deploy_config(_load_project(proj["id"]))
    src, secret = environments._source(cfg)
    assert src == "http://oauth2:glpat-secret@127.0.0.1:9/root/shop-deploy.git" and secret == "glpat-secret"
    assert environments.overlay_names(cfg) == []  # unreachable: no overlays, no error
    with pytest.raises(environments.EnvError) as exc:
        environments._commit_overlays(cfg, {"dev": "x"}, "m", "a")
    assert "glpat-secret" not in str(exc.value)


def test_dev_project_gets_its_pipeline_in_gitops(client, gitops):
    proj = client.post("/api/projects/from-template", json=DEV_BODY).json()
    from app.services import environments as env_store
    envs = env_store.list_envs(proj["id"])
    assert [(e["name"], e["promote_from"], e["qa"], e["protected"], e["node_port"]) for e in envs] == [
        ("dev", "", False, False, 30100), ("test", "dev", True, False, 30101),
        ("staging", "test", False, False, 30102), ("production", "staging", False, True, 30103)]
    files = subprocess.run(["git", "--git-dir", str(gitops), "ls-tree", "-r", "--name-only", "main"],
                           capture_output=True, text=True, check=True).stdout.split()
    assert "overlays/production/kustomization.yaml" in files
    prod = subprocess.run(["git", "--git-dir", str(gitops), "show", "main:overlays/production/kustomization.yaml"],
                          capture_output=True, text=True, check=True).stdout
    assert "namespace: shop-production" in prod and "shop-app" in prod and "count: 2" in prod
    from app.services import environments
    from app.services.deploy import deploy_config
    from app.api.workspace import _load_project

    assert environments.read_tag(deploy_config(_load_project(proj["id"])), "dev") == ""  # no build yet


def test_environments_on_the_form_are_checked(client, gitops):
    bad = [{"name": "dev", "auto_deploy": True}, {"name": "prod", "promote_from": "dev", "protected": True,
                                                   "approver_roles": ["PO"]}]
    body = json.loads(json.dumps(DEV_BODY))
    body["slots"]["cd"]["environments"] = bad
    res = client.post("/api/projects/from-template", json=body)
    assert res.status_code == 400 and "nobody in this project may approve" in res.text  # no PO in DEV_BODY
    body["slots"]["cd"]["environments"] = [{"name": "dev", "promote_from": "dev"}]
    res = client.post("/api/projects/from-template", json=body)
    assert res.status_code == 400 and "Environments" in res.text
    assert not any(p["key"] == "SHOP" for p in client.get("/api/projects").json())


def test_sandboxes_reach_the_code_host(client):
    from app.services import sandbox

    assert sandbox.reachable_url("http://localhost:8929") == "http://192.168.67.1:8929"
    assert sandbox.reachable_url("https://gitlab.example.com") == "https://gitlab.example.com"
    gitlab = {"id": "p1", "git_mode": "gitlab", "git_base_url": "http://localhost:8929/",
              "git_project_path": "shop/shop-demo", "git_token": "glpat-secret"}
    assert sandbox.repo_access(gitlab) == (
        "http://192.168.67.1:8929/shop/shop-demo.git", "http://oauth2:glpat-secret@192.168.67.1:8929")
    assert sandbox.repo_access({"id": "p2", "git_mode": "none"}) is None
    with pytest.raises(sandbox.SandboxError):
        sandbox.repo_access({**gitlab, "git_token": ""})
    with pytest.raises(sandbox.SandboxError, match="no longer supported"):
        sandbox.repo_access({"id": "p3", "git_mode": "local"})


def test_new_project_starts_its_workspaces(client, monkeypatch, gitops):
    import time

    from app.config import settings
    from app.services import code_host

    started = []

    async def fake_start(pid):
        started.append(pid)
        return [f"ws-shop-dev: sandbox ready ({pid})"]

    monkeypatch.setattr(code_host, "start_workspaces", fake_start)
    monkeypatch.setattr(settings, "start_workspaces_on_create", True)
    body = dict(DEV_BODY)
    proj = client.post("/api/projects/from-template", json=body).json()
    for _ in range(50):
        status = client.get(f"/api/projects/{proj['id']}/workspaces/status").json()
        if status["state"] == "done":
            break
        time.sleep(0.05)
    assert started == [proj["id"]] and status["report"] == [f"ws-shop-dev: sandbox ready ({proj['id']})"]
    from app.db import get_conn

    with get_conn() as conn:
        modes = {r[0] for r in conn.execute("SELECT exec_mode FROM servers WHERE project_id = ?", (proj["id"],))}
    assert modes == {"sandbox"}


def test_agents_are_told_what_their_workspace_holds(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from app.services.agent_runner import TurnContext, repo_note
    from tests.test_api import fake_sandboxes

    fake_sandboxes(monkeypatch, tmp_path)
    code = SimpleNamespace(default_branch="main", web_url="http://localhost:8929/shop/shop-demo")
    ws = tmp_path / "srv_t"
    ws.mkdir()
    server = {"id": "srv_t", "name": "ws-shop-dev", "exec_mode": "sandbox", "work_dir": "/workspace/repo", "read_only": 0}
    ctx = TurnContext(jira=None, jira_key="SHOP", server=server, role="DEV", code=code)

    missing = asyncio.run(repo_note(ctx))
    assert "does not hold a clone" in missing and "Code → Set up" in missing

    subprocess.run(["git", "init", "-q", "-b", "main", str(ws)], check=True)
    subprocess.run(["git", "-C", str(ws), "remote", "add", "origin",
                    "http://oauth2:glpat-secret@192.168.67.1:8929/shop/shop-demo.git"], check=True)
    note = asyncio.run(repo_note(ctx))
    assert "already a clone" in note and "origin http://192.168.67.1:8929/shop/shop-demo.git" in note
    assert "on branch" in note and "glpat-secret" not in note and "~/.git-credentials" in note

    assert asyncio.run(repo_note(TurnContext(jira=None, jira_key="SHOP", server=server, role="REVIEWER", code=code))) == ""
    assert asyncio.run(repo_note(TurnContext(jira=None, jira_key="SHOP", server=server, role="DEV"))) == ""


def test_a_new_platform_starts_without_projects(client):
    assert client.get("/api/projects").json() == []
