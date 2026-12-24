from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path):
    from app.config import settings

    settings.database_path = str(tmp_path / "test_platform.db")
    settings.llm_api_key = ""
    from app.main import app

    with TestClient(app) as c:
        yield c


DEV_BODY = {
    "template": "dev", "name": "Shop", "key": "SHOP",
    "slots": {
        "ticket": {"provider": "jira_mock"},
        "vcs": {"provider": "local_git"},
        "ci": {"provider": "jenkins", "values": {"username": "bot", "api_token": "jk-secret"}},
        "cd": {"provider": "argocd", "values": {"argocd_url": "https://argo.local", "gitops_repo": "data/remotes/shop.git",
                                                 "env_url_template": "http://10.0.0.1:{node_port}"}},
    },
    "agents": [{"role": r} for r in ("BA", "DEV", "REVIEWER", "TESTER", "DEVOPS")],
}

PV_BODY = {
    "template": "pv", "name": "Shop verification", "key": "SHOPV", "workspace": "sandbox",
    "fields": {"target_url": "https://shop.example.com/login", "extra_scope": "api.example.com"},
    "slots": {"ticket": {"provider": "jira_mock"}, "browser": {"provider": "playwright"}},
    "agents": [{"role": "TESTER"}, {"role": "PENTEST"}],
}


def test_templates_are_listed_without_mcp_wiring(client):
    ts = {t["id"]: t for t in client.get("/api/projects/templates").json()}
    assert set(ts) == {"dev", "pv"}
    slots = {s["id"]: s for s in ts["dev"]["slots"]}
    assert [p["id"] for p in slots["ci"]["providers"]] == ["platform_ci", "jenkins"]
    jenkins = slots["ci"]["providers"][1]
    assert jenkins["type"] == "mcp" and "mcp" not in jenkins and jenkins["roles"] == ["DEVOPS", "REVIEWER"]
    assert ts["pv"]["fields"][0]["key"] == "target_url"


def test_dev_project_from_template(client):
    res = client.post("/api/projects/from-template", json=DEV_BODY)
    assert res.status_code == 200, res.text
    proj = res.json()
    assert proj["template"] == "dev" and proj["git_mode"] == "local" and proj["key"] == "SHOP"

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
    assert deploy.jenkins_auth(proj["id"]).startswith("Basic ")


def test_project_tools_reach_the_right_agents(client):
    proj = client.post("/api/projects/from-template", json=DEV_BODY).json()
    from app.db import get_conn
    from app.services.project_setup import mcps_for_role

    with get_conn() as conn:
        assert [m["name"] for m in mcps_for_role(conn, proj["id"], "DEVOPS")] == ["Jenkins MCP"]
        assert mcps_for_role(conn, proj["id"], "DEV") == []


def test_tools_are_fixed_after_creation(client):
    proj = client.post("/api/projects/from-template", json=DEV_BODY).json()
    pid = proj["id"]
    assert client.put(f"/api/projects/{pid}/code", json={"git_mode": "gitlab"}).status_code == 409
    assert client.put(f"/api/projects/{pid}/jira", json={"jira_mode": "cloud"}).status_code == 409
    # Saving the same values (what a settings form sends back) and renewing a secret still work.
    assert client.put(f"/api/projects/{pid}/code", json={"git_mode": "local", "ci_command": "pytest"}).status_code == 200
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
    ({"workspace": "local"}, "sandbox"),
    ({"agents": [{"role": "PENTEST"}]}, "Tester (functional verification) agent is required"),
    ({"agents": [{"role": "TESTER"}, {"role": "DEV"}]}, "no DEV agent"),
    ({"slots": {"ticket": {"provider": "jira_mock"}}}, "Browser: pick a tool"),
    ({"fields": {"target_url": "https://a.com", "extra_scope": "bad host!"}}, "not a host name"),
])
def test_pv_request_is_checked(client, change, error):
    res = client.post("/api/projects/from-template", json={**PV_BODY, **change})
    assert res.status_code in (400, 422) and error in res.text, res.text


def test_cd_needs_jenkins_and_keys_are_unique(client):
    body = {**DEV_BODY, "slots": {**DEV_BODY["slots"], "ci": {"provider": "platform_ci"}}}
    res = client.post("/api/projects/from-template", json=body)
    assert res.status_code == 400 and "needs jenkins as CI" in res.text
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
