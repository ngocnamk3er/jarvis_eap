from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path):
    from app.config import settings

    settings.llm_api_key = ""
    settings.start_workspaces_on_create = False  # no clones or sandboxes from the API tests
    settings.mr_watch_seconds = 0  # no background merge request watcher
    settings.docker_cd_seconds = 0  # no background Docker deployer
    settings.orchestrator_seconds = 0  # no background orchestrator watcher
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
    # both on GitLab (no repository kept by the platform): existing ones, or made by the platform there
    assert [p["id"] for p in slots["vcs"]["providers"]] == ["gitlab", "gitlab_new"]
    assert [p["id"] for p in slots["ci"]["providers"]] == ["builtin", "jenkins"]  # the platform's own CI first
    jenkins = slots["ci"]["providers"][1]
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


def _wait_setup(client, pid, until=("done", "failed")):
    import time

    for _ in range(100):
        status = client.get(f"/api/projects/{pid}/setup").json()
        if status["state"] in until:
            return status
        time.sleep(0.03)
    raise AssertionError(status)


def test_new_project_is_set_up_step_by_step(client, monkeypatch, gitops):
    from types import SimpleNamespace

    from app.config import settings
    from app.services import code_host, pipeline, project_setup

    calls = []

    async def fake_start(pid):
        calls.append(("sandboxes", pid))
        return ["ws-shop-dev: sandbox ready"]

    async def no_discovery(pid):
        return None

    async def check(url, auth):
        calls.append(("check", url, auth))
        return "bot"

    async def put_credential(url, auth, ctx, token):
        calls.append(("credential", ctx["credential_id"], token))
        return "created"

    async def put_job(url, auth, name, xml):
        calls.append(("job", name, xml))
        return "created"

    async def propose(self, branch, files, title, description, author):
        calls.append(("mr", branch, sorted(files), title))
        return SimpleNamespace(iid=7, url="http://gitlab/shop/shop-demo/-/merge_requests/7")

    monkeypatch.setattr(code_host, "start_workspaces", fake_start)
    monkeypatch.setattr(project_setup, "discover_all", no_discovery)
    from app.services import setup_run

    async def tools_listed(pid):
        return "listed Jenkins MCP", ""

    monkeypatch.setitem(setup_run.RUNNERS, "tools", tools_listed)
    monkeypatch.setattr(pipeline, "check_jenkins", check)
    monkeypatch.setattr(pipeline, "put_credential", put_credential)
    monkeypatch.setattr(pipeline, "put_job", put_job)
    monkeypatch.setattr(code_host.RestGitLab, "propose_files", propose)
    monkeypatch.setattr(settings, "start_workspaces_on_create", True)

    body = {**DEV_BODY, "pipeline": {"values": {"test_command": "npm test", "mr_job": "shop-check"}}}
    proj = client.post("/api/projects/from-template", json=body).json()
    status = _wait_setup(client, proj["id"])
    steps = {s["id"]: s for s in status["steps"]}
    assert status["state"] == "done", status
    assert steps["gitops"]["detail"].startswith("base/ and overlays dev, test")
    assert steps["argocd"]["state"] == "skipped" and "by hand" in steps["argocd"]["detail"]  # no ArgoCD token
    assert "MR !7" in steps["pipeline_mr"]["detail"] and steps["pipeline_mr"]["link"].endswith("/7")
    assert status["todo"][0]["text"].startswith("Merge MR !7")
    assert ("credential", "shop-gitlab", "glpat-secret") in calls
    jobs = {c[1]: c[2] for c in calls if c[0] == "job"}
    assert set(jobs) == {"shop-check", "shop-ci", "shop-promote"}
    assert "<scriptPath>jenkins/mr.Jenkinsfile</scriptPath>" in jobs["shop-check"]
    assert "glpat-secret" not in "".join(jobs.values()) and "jk-secret" not in "".join(jobs.values())
    mr = next(c for c in calls if c[0] == "mr")
    assert mr[1] == "jarvis/ci-pipeline" and mr[2] == ["Jenkinsfile", "jenkins/mr.Jenkinsfile",
                                                       "jenkins/promote.Jenkinsfile"]
    assert ("sandboxes", proj["id"]) in calls

    # the GitOps repository got its base with the overlays, and the overlays pull from the cluster's registry
    out = subprocess.run(["git", "--git-dir", str(gitops), "show", "main:base/deployment.yaml"],
                         capture_output=True, text=True).stdout
    assert "name: shop" in out and "containerPort: 8080" in out
    overlay = subprocess.run(["git", "--git-dir", str(gitops), "show", "main:overlays/dev/kustomization.yaml"],
                             capture_output=True, text=True).stdout
    assert "newName: 192.168.77.250:5000/shop-app" in overlay

    # a failed step says why and runs again
    async def refuse(url, auth):
        raise pipeline.PipelineError("Jenkins refused the user and API token (HTTP 401)")

    monkeypatch.setattr(pipeline, "check_jenkins", refuse)
    client.post(f"/api/projects/{proj['id']}/setup/jenkins/retry")
    status = _wait_setup(client, proj["id"])
    assert status["state"] == "failed" and "HTTP 401" in next(s for s in status["steps"] if s["id"] == "jenkins")["detail"]
    assert client.post(f"/api/projects/{proj['id']}/setup/project/retry").status_code == 400

    from app.db import get_conn

    with get_conn() as conn:
        modes = {r[0] for r in conn.execute("SELECT exec_mode FROM servers WHERE project_id = ?", (proj["id"],))}
    assert modes == {"sandbox"}


def test_pipeline_preview_follows_the_form(client):
    body = {**DEV_BODY, "pipeline": {"values": {"test_command": "go test ./...", "test_image": "golang:1.23"}}}
    preview = client.post("/api/projects/pipeline-preview", json=body).json()
    assert preview["error"] is None and [j["name"] for j in preview["jobs"]] == ["shop-mr-ci", "shop-ci", "shop-promote"]
    files = {f["path"]: f for f in preview["files"]}
    assert "TEST_CMD = 'go test ./...'" in files["Jenkinsfile"]["content"]
    assert files["base/deployment.yaml"]["if_missing"] and files["Jenkinsfile"]["repo"] == "shop/shop-demo"
    assert "glpat-secret" not in json.dumps(preview)

    no_cd = {**DEV_BODY, "slots": {k: v for k, v in DEV_BODY["slots"].items() if k != "cd"}}
    preview = client.post("/api/projects/pipeline-preview", json=no_cd).json()
    assert [f["path"] for f in preview["files"]] == ["Jenkinsfile", "jenkins/mr.Jenkinsfile"]
    assert "docker push" not in preview["files"][0]["content"]

    # quotes in the test command stay one Groovy string
    tricky = {**DEV_BODY, "pipeline": {"values": {"test_command": "echo 'it''s' && make test"}}}
    text = client.post("/api/projects/pipeline-preview", json=tricky).json()["files"][0]["content"]
    assert "TEST_CMD = 'echo \\'it\\'\\'s\\' && make test'" in text

    edited = {**DEV_BODY, "pipeline": {"files": {"README.md": "x"}}}
    res = client.post("/api/projects/from-template", json=edited)
    assert res.status_code == 400 and "no file README.md" in res.text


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
    # the clone is never refreshed by the platform: the agent is told to fetch, and how old its checkout is
    assert "Nobody updates this clone" in note and "`git fetch --prune origin`" in note and "deleted on GitLab" in note and "git pull --ff-only" in note
    assert "last commit is from" not in note  # no commit yet
    # other agents see only what reaches GitLab, Jira or the thread
    assert "yours alone" in note and "Commit and push before you hand off" in note
    subprocess.run(["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                    "--allow-empty", "-m", "start"], check=True)
    assert "on branch main (its last commit is from 20" in asyncio.run(repo_note(ctx))

    assert asyncio.run(repo_note(TurnContext(jira=None, jira_key="SHOP", server=server, role="REVIEWER", code=code))) == ""
    assert asyncio.run(repo_note(TurnContext(jira=None, jira_key="SHOP", server=server, role="DEV"))) == ""


def test_a_new_platform_starts_without_projects(client):
    assert client.get("/api/projects").json() == []


def test_the_platform_starts_the_test_job_once_per_new_head(client, monkeypatch, gitops):
    import asyncio
    from types import SimpleNamespace

    from app.db import get_conn
    from app.services import mr_ci, pipeline

    proj = client.post("/api/projects/from-template", json=DEV_BODY).json()
    with get_conn() as conn:
        project = dict(conn.execute("SELECT * FROM projects WHERE id = ?", (proj["id"],)).fetchone())
    started = []

    async def start_build(url, auth, job, params):
        started.append((url, job, params))

    monkeypatch.setattr(pipeline, "start_build", start_build)
    merged = False

    async def pipeline_merged(project):
        return merged

    monkeypatch.setattr(mr_ci, "_pipeline_merged", pipeline_merged)
    mr = SimpleNamespace(iid=3, sha="abc1234def", source_branch="feat/x", pipeline="none")
    assert not asyncio.run(mr_ci.test_head(project, mr))  # "Add CI pipeline" not merged: the job has no Jenkinsfile
    merged = True
    assert asyncio.run(mr_ci.test_head(project, mr))
    assert not asyncio.run(mr_ci.test_head(project, mr))  # the same head is not started twice
    assert not asyncio.run(mr_ci.test_head(project, SimpleNamespace(**{**vars(mr), "sha": "fff0000", "pipeline": "success"})))
    assert started == [("http://localhost:8080", "shop-mr-ci", {"SHA": "abc1234def", "BRANCH": "feat/x"})]


def test_an_older_project_is_given_the_generated_pipeline(client, monkeypatch, gitops):
    from app.db import get_conn
    from app.services import setup_run

    proj = client.post("/api/projects/from-template", json=DEV_BODY).json()
    _wait_setup(client, proj["id"])
    with get_conn() as conn:  # as made before the pipeline step existed: its own names, no pipeline
        cfg = json.loads(conn.execute("SELECT deploy_json FROM projects WHERE id = ?", (proj["id"],)).fetchone()[0])
        for k in ("pipeline", "mr_job", "image_registry"):
            cfg.pop(k, None)
        cfg.update(app_name="shop", image="shop-app", ci_job="shop-ci", promote_job="shop-promote")
        conn.execute("UPDATE projects SET deploy_json = ? WHERE id = ?", (json.dumps(cfg), proj["id"]))
    ran = []

    async def fake(project_id):
        ran.append(project_id)
        return "ok", ""

    monkeypatch.setitem(setup_run.RUNNERS, "jenkins", fake)
    monkeypatch.setitem(setup_run.RUNNERS, "pipeline_mr", fake)
    bad = client.post(f"/api/projects/{proj['id']}/pipeline", json={"values": {"app_port": "x"}})
    assert bad.status_code == 400 and "Port" in bad.json()["detail"]
    r = client.post(f"/api/projects/{proj['id']}/pipeline", json={"values": {"mr_job": "shop-mr-ci"}})
    assert r.status_code == 200, r.text
    assert [s["id"] for s in r.json()["steps"]] == ["jenkins", "pipeline_mr"]
    assert _wait_setup(client, proj["id"])["state"] == "done" and ran == [proj["id"]] * 2
    with get_conn() as conn:
        cfg = json.loads(conn.execute("SELECT deploy_json FROM projects WHERE id = ?", (proj["id"],)).fetchone()[0])
    ctx = cfg["pipeline"]["ctx"]
    assert cfg["mr_job"] == "shop-mr-ci" and cfg["image_registry"] == "192.168.77.250:5000"
    assert (ctx["ci_job"], ctx["promote_job"], ctx["image"], ctx["app_name"]) == ("shop-ci", "shop-promote", "shop-app", "shop")
    assert client.post("/api/projects/nope/pipeline", json={}).status_code == 404


def test_old_workspaces_become_sandboxes_and_overlays_need_their_image(client, gitops):
    import pytest

    from app.db import _servers_to_sandboxes, get_conn
    from app.services import environments

    proj = client.post("/api/projects/from-template", json=DEV_BODY).json()
    with get_conn() as conn:
        owner = conn.execute("SELECT id FROM members WHERE project_id = ? AND role = 'DEV'", (proj["id"],)).fetchone()[0]
        for sid, who in (("srv_old_dev", owner), ("srv_old_env", None)):  # a member's folder; a shared environment
            conn.execute("INSERT INTO servers (id, project_id, name, scope, env_tier, owner_member_id, exec_mode, "
                         "work_dir) VALUES (?, ?, ?, 'personal', 'personal', ?, 'local', '/home/someone/ws')",
                         (sid, proj["id"], sid, who))
    with get_conn() as conn:  # as scripts/sqlite_to_postgres.py does with an old database
        _servers_to_sandboxes(conn)
        rows = {r[0]: r[1:] for r in conn.execute(
            "SELECT id, exec_mode, host, work_dir FROM servers WHERE id LIKE 'srv_old_%'")}
    assert rows["srv_old_dev"] == ("sandbox", "ws-srv-old-dev", "/workspace/repo")
    assert rows["srv_old_env"][0] == "local"  # no owner: stays retired
    with pytest.raises(environments.EnvError, match="image, image_registry, app_name"):
        environments.overlay_yaml({}, {"name": "dev", "replicas": 1, "node_port": 30100}, "abc1234")


def _fake_argocd(monkeypatch, *, allowed=True):
    """ArgoCD's API, answered in memory. Returns the requests made."""
    import httpx

    from app.services import argocd

    seen: list[tuple] = []
    appsets: dict[str, dict] = {}

    async def call(method, url, auth, path, **kw):
        seen.append((method, url, auth, path, kw.get("json")))
        if path == "/api/v1/session/userinfo":
            return httpx.Response(200, json={"loggedIn": auth == "Bearer argo-secret", "username": "jarvis"})
        if path.startswith("/api/v1/account/can-i/"):
            return httpx.Response(200, json={"value": "yes" if allowed else "no"})
        if path.startswith("/api/v1/repositories"):
            return httpx.Response(200, json={})
        if method == "GET" and path.startswith("/api/v1/applicationsets/"):
            name = path.rsplit("/", 1)[1]
            return httpx.Response(200 if name in appsets else 404, json=appsets.get(name, {}))
        if method == "POST" and path.startswith("/api/v1/applicationsets"):
            appsets[kw["json"]["metadata"]["name"]] = kw["json"]
            return httpx.Response(200, json=kw["json"])
        return httpx.Response(404, json={"message": "not found"})

    monkeypatch.setattr(argocd, "_call", call)
    return seen


def test_the_platform_makes_the_argocd_applicationset(client, monkeypatch, gitops):
    from app.services import setup_run

    seen = _fake_argocd(monkeypatch)

    async def nothing(pid):
        return "skipped in this test", ""

    for step in ("tools", "jenkins", "pipeline_mr"):
        monkeypatch.setitem(setup_run.RUNNERS, step, nothing)
    cd = {**DEV_BODY["slots"]["cd"]["values"], "token": "argo-secret"}
    body = {**DEV_BODY, "slots": {**DEV_BODY["slots"], "cd": {"provider": "argocd", "values": cd}}}
    proj = client.post("/api/projects/from-template", json=body).json()
    status = _wait_setup(client, proj["id"])
    step = next(s for s in status["steps"] if s["id"] == "argocd")
    assert step["state"] == "done", step
    assert "ApplicationSet shop created" in step["detail"] and step["link"] == "https://argo.local/applications"

    repo = next(r for r in seen if r[3].startswith("/api/v1/repositories"))
    assert repo[4] == {"type": "git", "repo": str(gitops), "username": "oauth2", "password": "glpat-secret"}
    spec = next(r for r in seen if r[0] == "POST" and r[3].startswith("/api/v1/applicationsets"))[4]
    assert spec["metadata"] == {"name": "shop", "namespace": "argocd",
                                "labels": {"app.kubernetes.io/managed-by": "jarvis"}}
    gen = spec["spec"]["generators"][0]["git"]
    assert gen["repoURL"] == str(gitops) and gen["directories"] == [{"path": "overlays/*"}]
    tpl = spec["spec"]["template"]
    assert tpl["metadata"]["name"] == "shop-{{.path.basename}}"
    assert tpl["spec"]["destination"]["namespace"] == "shop-{{.path.basename}}"
    assert tpl["spec"]["syncPolicy"]["automated"] == {"prune": True, "selfHeal": True}
    assert {r[2] for r in seen} == {"Bearer argo-secret"}

    # the token is kept like an MCP's: masked when listed, never in the tool's config
    tools = client.get(f"/api/projects/{proj['id']}/tools").json()
    argo = next(t for t in tools if t["provider"] == "argocd")
    assert argo["has_credentials"] and argo["headers"] == {"Authorization": "••••"}
    assert "argo-secret" not in json.dumps(tools)

    # running it again updates the same ApplicationSet
    client.post(f"/api/projects/{proj['id']}/setup/argocd/retry")
    status = _wait_setup(client, proj["id"])
    assert "ApplicationSet shop updated" in next(s for s in status["steps"] if s["id"] == "argocd")["detail"]


def test_argocd_sees_gitlab_at_its_own_address_and_the_token_is_checked(client, monkeypatch):
    from app.services import argocd

    cfg = {"gitops_repo": "http://localhost:8929/shop/shop-deploy.git", "argocd_gitlab_url": "http://192.168.77.1:8929/"}
    assert argocd.repo_url(cfg, "http://localhost:8929") == "http://192.168.77.1:8929/shop/shop-deploy.git"
    assert argocd.repo_url({**cfg, "argocd_gitlab_url": ""}, "http://localhost:8929") == cfg["gitops_repo"]

    _fake_argocd(monkeypatch, allowed=False)
    cd = {**DEV_BODY["slots"]["cd"]["values"], "token": "argo-secret"}
    body = {**DEV_BODY, "slots": {**DEV_BODY["slots"], "cd": {"provider": "argocd", "values": cd}}}
    checks = {c["name"]: c for c in client.post("/api/projects/check-tools", json=body).json()["checks"]}
    assert not checks["ArgoCD"]["ok"] and "may not create applicationsets" in checks["ArgoCD"]["detail"]

    _fake_argocd(monkeypatch)
    checks = {c["name"]: c for c in client.post("/api/projects/check-tools", json=body).json()["checks"]}
    assert checks["ArgoCD"] == {"name": "ArgoCD", "ok": True, "detail": "signed in as jarvis"}


class _FakeGitLab:
    """GitLab's REST API for repo_setup, in memory."""

    def __init__(self, level=50, admin=False):
        self.level, self.admin = level, admin
        self.groups = {"projects": {"id": 1, "full_path": "projects"}}
        self.projects: dict[str, dict] = {}
        self.branches: set[tuple[int, str]] = set()
        self.commits: list[tuple[int, dict]] = []
        self.protected: dict[int, dict] = {}
        self.tokens: list[dict] = []

    async def req(self, method, path, **kw):
        from urllib.parse import unquote

        body = kw.get("json") or {}
        parts = path.strip("/").split("/")
        if path == "/user":
            return {"id": 9, "username": "owner", "is_admin": self.admin, "can_create_group": self.admin}
        if parts[0] == "groups" and method == "GET" and len(parts) == 2:
            return self.groups.get(unquote(parts[1]))
        if parts[0] == "groups" and "members" in parts:
            return {"access_level": self.level}
        if path == "/groups" and method == "POST":
            parent = next((g for g in self.groups.values() if g["id"] == body.get("parent_id")), None)
            full = f"{parent['full_path']}/{body['path']}" if parent else body["path"]
            self.groups[full] = {"id": len(self.groups) + 1, "full_path": full}
            return self.groups[full]
        if parts[0] == "groups" and parts[-1] == "access_tokens":
            self.tokens.append({"group": int(parts[1]), **body})
            return {"token": f"glpat-new-{len(self.tokens)}"}
        if parts[0] == "projects" and method == "GET" and len(parts) == 2:
            return self.projects.get(unquote(parts[1]))
        if path == "/projects" and method == "POST":
            group = next(g for g in self.groups.values() if g["id"] == body["namespace_id"])
            full = f"{group['full_path']}/{body['path']}"
            self.projects[full] = {"id": 100 + len(self.projects), "path_with_namespace": full,
                                   "auto_devops_enabled": body.get("auto_devops_enabled", True)}  # GitLab's default
            return self.projects[full]
        if "branches" in parts:
            return {"name": parts[-1]} if (int(parts[1]), unquote(parts[-1])) in self.branches else None
        if parts[-1] == "commits" and method == "POST":
            self.commits.append((int(parts[1]), body))
            self.branches.add((int(parts[1]), body["branch"]))
            return {"id": "abc"}
        if "protected_branches" in parts:
            if method == "POST":
                self.protected[int(parts[1])] = body
            return {}
        raise AssertionError(f"unexpected GitLab call {method} {path}")


NEW_REPOS_BODY = {
    "template": "dev", "name": "Shop", "key": "SHOP",
    "slots": {
        "ticket": {"provider": "jira_mock"},
        "vcs": {"provider": "gitlab_new", "values": {"base_url": "http://127.0.0.1:9", "parent_group": "projects",
                                                     "setup_token": "glpat-owner-setup"}},
        "ci": {"provider": "jenkins", "values": {"username": "bot", "api_token": "jk-secret"}},
    },
    "agents": [{"role": r} for r in ("BA", "DEV", "REVIEWER")],
}


def test_the_platform_makes_the_repositories_with_a_starter_app(client, monkeypatch):
    from app.db import get_conn
    from app.services import repo_setup, setup_run

    gl = _FakeGitLab()
    monkeypatch.setattr(repo_setup._GitLab, "req", lambda self, *a, **kw: gl.req(*a, **kw))

    async def nothing(pid):
        return "skipped in this test", ""

    for step in ("tools", "jenkins", "pipeline_mr"):
        monkeypatch.setitem(setup_run.RUNNERS, step, nothing)
    proj = client.post("/api/projects/from-template", json=NEW_REPOS_BODY).json()
    assert proj.get("id"), proj
    status = _wait_setup(client, proj["id"])
    repos = next(s for s in status["steps"] if s["id"] == "repos")
    assert repos["state"] == "done" and "group projects/shop, projects/shop/shop, projects/shop/shop-deploy" in repos["detail"]
    # both repositories are made without Auto DevOps (GitLab would queue jobs no runner may run)
    assert [gl.projects[p]["auto_devops_enabled"] for p in ("projects/shop/shop", "projects/shop/shop-deploy")] == [False, False]

    code, deploy = gl.projects["projects/shop/shop"]["id"], gl.projects["projects/shop/shop-deploy"]["id"]
    starter_files = {a["file_path"]: a["content"] for pid, c in gl.commits if pid == code for a in c["actions"]}
    assert {"app.py", "test_app.py", "Dockerfile", "README.md"} <= set(starter_files)
    # an empty spec from the start, so agents reading docs/spec/README.md find it
    assert {"docs/spec/README.md", "docs/spec/changelog.md"} <= set(starter_files)
    assert "R-<AREA>-<n>" in starter_files["docs/spec/README.md"]
    assert "EXPOSE 8080" in starter_files["Dockerfile"] and '"/health"' in starter_files["app.py"]
    assert gl.protected[code] == {"name": "main", "push_access_level": 0, "merge_access_level": 40}
    assert gl.protected[deploy] == {"name": "main", "push_access_level": 30, "merge_access_level": 30}
    assert gl.tokens[0]["group"] == gl.groups["projects/shop"]["id"] and gl.tokens[0]["access_level"] == 30

    # the project keeps the new Developer token, never the setup token
    with get_conn() as conn:
        row = dict(conn.execute("SELECT * FROM projects WHERE id = ?", (proj["id"],)).fetchone())
        tools = [dict(r) for r in conn.execute("SELECT * FROM project_tools WHERE project_id = ?", (proj["id"],))]
    assert row["git_token"] == "glpat-new-1" and row["git_project_path"] == "projects/shop/shop"
    assert "glpat-owner-setup" not in json.dumps([row, tools], default=str)
    ctx = json.loads(row["deploy_json"])["pipeline"]["ctx"]
    assert ctx["app_path"] == "projects/shop/shop"

    # made again (a retry after a failure): what is there is reused, main is left alone
    from app.services.repo_setup import provision

    import asyncio

    again = asyncio.run(provision("http://127.0.0.1:9", "glpat-owner-setup", "projects", "SHOP", "Shop", "main",
                                  {"app.py": "x"}, {"README.md": "x"}))
    assert again["detail"].startswith("reused what was there") and len(gl.commits) == 2


def test_the_starter_app_passes_its_own_tests(tmp_path):
    import sys

    from app.services import starter

    for path, text in starter.files('Shop "Demo"', "SHOP", 8080, "health").items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=tmp_path,
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    files = starter.files("Shop", "SHOP", 8080, "/health")
    # what the app needs goes in requirements.txt: CI installs it (the default test command) and so does the image
    assert "requirements.txt" in files and "pip install --no-cache-dir -r requirements.txt" in files["Dockerfile"]
    assert "COPY . ." in files["Dockerfile"] and "test_*.py" in files[".dockerignore"]
    from app.project_templates import DEFAULT_TEST_COMMAND
    assert "-r requirements.txt" in DEFAULT_TEST_COMMAND
    other = starter.files("Shop", "SHOP", 9000, "/ready")  # the port and health path on the form
    assert "EXPOSE 9000" in other["Dockerfile"] and '"/ready"' in other["app.py"] and '"9000"' in other["app.py"]


def test_new_repositories_on_the_form(client, monkeypatch):
    from app.services import repo_setup

    # the GitOps repository is not asked for: it is made with the code one
    with_cd = {**NEW_REPOS_BODY, "slots": {**NEW_REPOS_BODY["slots"], "cd": {"provider": "argocd", "values": {
        "argocd_url": "https://argo.local", "env_url_template": "http://10.0.0.1:{node_port}"}}}}
    preview = client.post("/api/projects/pipeline-preview", json=with_cd).json()
    assert "projects/shop/shop-deploy" in json.dumps(preview), preview
    bad = {**NEW_REPOS_BODY, "slots": {**NEW_REPOS_BODY["slots"], "vcs": {"provider": "gitlab_new", "values": {
        **NEW_REPOS_BODY["slots"]["vcs"]["values"], "parent_group": "bad group!"}}}}
    assert "not a GitLab group path" in client.post("/api/projects/from-template", json=bad).json()["detail"]

    gl = _FakeGitLab(level=40)
    monkeypatch.setattr(repo_setup._GitLab, "req", lambda self, *a, **kw: gl.req(*a, **kw))
    checks = {c["name"]: c for c in client.post("/api/projects/check-tools", json=NEW_REPOS_BODY).json()["checks"]}
    assert checks["GitLab"]["ok"] and "makes group projects/shop" in checks["GitLab"]["detail"]
    gl.level = 30
    checks = {c["name"]: c for c in client.post("/api/projects/check-tools", json=NEW_REPOS_BODY).json()["checks"]}
    assert not checks["GitLab"]["ok"] and "needs Maintainer or Owner" in checks["GitLab"]["detail"]


# ------------------------------------------------------------------------------------------------ Docker as CD

def _docker_body(gitops: Path) -> dict:
    body = json.loads(json.dumps(DEV_BODY))
    body["slots"]["cd"] = {"provider": "docker", "values": {"gitops_repo": str(gitops),
                                                          "env_url_template": "http://10.0.0.1:{node_port}"}}
    return body


def _set_version(gitops: Path, tmp_path: Path, env: str, tag: str) -> None:
    """What Jenkins does after a build: change overlays/<env>'s version line and push."""
    work = tmp_path / f"jenkins-{env}-{tag}"
    subprocess.run(["git", "clone", "-q", str(gitops), str(work)], check=True)
    f = work / "overlays" / env / "kustomization.yaml"
    f.write_text(f.read_text().replace('newTag: "0000000"', f'newTag: "{tag}"'))
    for cmd in (["add", "-A"], ["-c", "user.name=j", "-c", "user.email=j@j", "commit", "-qm", "ci"],
                ["push", "-q", "origin", "HEAD:main"]):
        subprocess.run(["git", "-C", str(work), *cmd], check=True)


def test_docker_is_the_second_cd_tool_and_needs_no_registry(client, gitops):
    ts = {t["id"]: t for t in client.get("/api/projects/templates").json()}
    cd = {s["id"]: s for s in ts["dev"]["slots"]}["cd"]
    assert [p["id"] for p in cd["providers"]] == ["argocd", "docker"]
    docker = cd["providers"][1]
    assert docker["replicas"] is False and {e["replicas"] for e in docker["environments"]} == {1}
    registry = next(f for f in ts["dev"]["pipeline"]["fields"] if f["key"] == "registry")
    assert registry["skip_when"] == {"cd": "docker"}

    res = client.post("/api/projects/from-template", json=_docker_body(gitops))
    assert res.status_code == 200, res.text
    pid = res.json()["id"]
    from app.db import get_conn
    from app.services import environments, project_setup

    with get_conn() as conn:
        cfg = json.loads(conn.execute("SELECT deploy_json FROM projects WHERE id = ?", (pid,)).fetchone()[0])
    assert cfg["cd"] == "docker" and cfg["bind_address"] == "0.0.0.0" and "argocd_url" not in cfg
    assert cfg["image_registry"] == "" and cfg["pipeline"]["ctx"]["cd_kind"] == "docker"
    assert [e["url"] for e in environments.list_envs(pid)][:2] == ["http://10.0.0.1:30100", "http://10.0.0.1:30101"]

    dev = subprocess.run(["git", "--git-dir", str(gitops), "show", "main:overlays/dev/kustomization.yaml"],
                         capture_output=True, text=True, check=True).stdout
    assert "newName: shop-app\n" in dev and "value: 30100" in dev  # the local image, no registry

    files = project_setup.pipeline_files(cfg)
    ci = files["Jenkinsfile"]
    assert "docker push" not in ci and "REGISTRY" not in ci and '-t "$IMAGE:$TAG"' in ci
    assert "stage('Deploy (GitOps)')" in ci and "ROLLOUT = 'the platform\\'s Docker deployer'" in ci
    assert "ROLLOUT" in files["jenkins/promote.Jenkinsfile"]


def test_argocd_projects_keep_their_registry(client, gitops):
    proj = client.post("/api/projects/from-template", json=DEV_BODY).json()
    from app.db import get_conn
    from app.services import project_setup

    with get_conn() as conn:
        cfg = json.loads(conn.execute("SELECT deploy_json FROM projects WHERE id = ?", (proj["id"],)).fetchone()[0])
    assert cfg["cd"] == "argocd" and cfg["image_registry"] == "192.168.77.250:5000"
    ci = project_setup.pipeline_files(cfg)["Jenkinsfile"]
    assert 'docker push -q "$REGISTRY/$IMAGE:$TAG"' in ci and "ROLLOUT = 'ArgoCD'" in ci


def test_docker_environments_are_single_containers(client, gitops):
    body = _docker_body(gitops)
    body["slots"]["cd"]["environments"] = [{"name": "dev", "auto_deploy": True, "replicas": 3}]
    pid = client.post("/api/projects/from-template", json=body).json()["id"]
    from app.services import environments
    assert [e["replicas"] for e in environments.list_envs(pid)] == [1]


def test_docker_bind_address_is_checked(client, gitops):
    body = _docker_body(gitops)
    body["slots"]["cd"]["values"]["bind_address"] = "everywhere"
    res = client.post("/api/projects/from-template", json=body)
    assert res.status_code == 400 and "IPv4" in res.text


def test_docker_plan_follows_git():
    from app.services import docker_cd

    cfg = {"app_name": "shop", "image": "shop-app", "bind_address": "0.0.0.0"}
    overlay = ('images:\n  - name: shop-app\n    newName: shop-app\n    newTag: "{tag}"\n'
               "patches:\n  - target: {{kind: Service, name: shop}}\n    patch: |-\n      - op: replace\n"
               "        path: /spec/ports/0/nodePort\n        value: {port}\n")
    want = docker_cd.desired(cfg, {"dev": overlay.format(tag="abc1234", port=30100),
                                   "test": overlay.format(tag="0000000", port=30101)})
    assert want["dev"] == {"env": "dev", "waiting": False, "name": "jarvis-shop-dev", "image": "shop-app:abc1234",
                           "tag": "abc1234", "port": 30100, "bind": "0.0.0.0"}
    assert want["test"]["waiting"]

    up = {"name": "jarvis-shop-dev", "state": "running", "env": "dev", "image": "shop-app:abc1234", "port": "30100",
          "bind": "0.0.0.0"}
    assert docker_cd.plan(want, [up]) == []  # matches: nothing to do
    assert docker_cd.plan(want, []) == [("run", want["dev"])]  # missing
    assert docker_cd.plan(want, [{**up, "image": "shop-app:old0000"}]) == [("run", want["dev"])]  # new version
    assert docker_cd.plan(want, [{**up, "state": "exited"}]) == [("run", want["dev"])]  # stopped by hand
    gone = {**up, "name": "jarvis-shop-staging", "env": "staging"}
    assert docker_cd.plan(want, [up, gone]) == [("remove", gone)]  # overlay removed


def test_docker_deployer_runs_what_git_asks_for(client, gitops, tmp_path, monkeypatch):
    import asyncio

    from app.services import docker_cd
    from app.services.deploy import deploy_config
    from app.api.workspace import _load_project

    pid = client.post("/api/projects/from-template", json=_docker_body(gitops)).json()["id"]
    calls: list[tuple] = []
    running: list[dict] = []

    async def fake_docker(*args, timeout=120):
        calls.append(args)
        if args[0] == "ps":
            return 0, "\n".join("|".join(c[k] for k in ("name", "state", "env", "image", "port", "bind"))
                                for c in running), ""
        if args[:2] == ("image", "inspect"):
            return (0, "sha256:x", "") if args[-1] == "shop-app:abc1234" else (1, "", "No such image")
        return 0, "", ""

    monkeypatch.setattr(docker_cd, "_docker", fake_docker)
    project = _load_project(pid)

    # before the first build: nothing runs, every environment waits
    states = asyncio.run(docker_cd.reconcile(project, deploy_config(project)))
    assert {s["state"] for s in states.values()} == {"waiting"}
    assert not [c for c in calls if c[0] == "run"]

    # CI built abc1234 for dev: its container is made from the local image
    _set_version(gitops, tmp_path, "dev", "abc1234")
    from app.services import environments
    environments._snapshots.clear()
    states = asyncio.run(docker_cd.reconcile(project, deploy_config(project)))
    run = next(c for c in calls if c[0] == "run")
    assert "jarvis-shop-dev" in run and "0.0.0.0:30100:8080" in run and "shop-app:abc1234" in run
    assert "APP_VERSION=abc1234" in run and "jarvis.project=shop" in run and "--restart" in run
    assert states["dev"]["state"] == "running" and states["test"]["state"] == "waiting"

    # an image that is not on this machine: reported, the old container is left alone
    calls.clear()
    _set_version(gitops, tmp_path, "test", "def5678")
    environments._snapshots.clear()
    running.append({"name": "jarvis-shop-dev", "state": "running", "env": "dev", "image": "shop-app:abc1234",
                    "port": "30100", "bind": "0.0.0.0"})
    states = asyncio.run(docker_cd.reconcile(project, deploy_config(project)))
    assert states["test"]["state"] == "error" and "not on this machine" in states["test"]["detail"]
    assert not [c for c in calls if c[0] in ("run", "rm")]

    # the status page shows the deployer's state next to each environment
    status = client.get(f"/api/projects/{pid}/deploy").json()
    assert status["cd"] == "docker"
    assert next(e for e in status["envs"] if e["name"] == "dev")["runtime"]["state"] == "running"


def test_docker_deployer_changes_nothing_when_git_cannot_be_read(client, gitops, monkeypatch):
    import asyncio
    import shutil

    from app.services import docker_cd, environments
    from app.services.deploy import deploy_config
    from app.api.workspace import _load_project

    pid = client.post("/api/projects/from-template", json=_docker_body(gitops)).json()["id"]
    calls: list[tuple] = []

    async def fake_docker(*args, timeout=120):
        calls.append(args)
        return 0, "jarvis-shop-dev|running|dev|shop-app:abc1234|30100|0.0.0.0", ""

    monkeypatch.setattr(docker_cd, "_docker", fake_docker)
    shutil.rmtree(gitops)
    environments._snapshots.clear()
    project = _load_project(pid)
    states = asyncio.run(docker_cd.reconcile(project, deploy_config(project)))
    assert calls == [] and {s["state"] for s in states.values()} == {"error"}


# ------------------------------------------------------------------------------------------------ the platform's own CI

def _own_ci_body(gitops: Path) -> dict:
    body = _docker_body(gitops)
    body["slots"]["ci"] = {"provider": "builtin"}
    return body


@pytest.fixture()
def code_repo(tmp_path: Path) -> tuple[Path, str]:
    """The project's code repository (a bare repository standing in for GitLab) with one commit on main."""
    bare, work = tmp_path / "code.git", tmp_path / "code"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    (work / "app.py").write_text("print('hi')\n")
    (work / "Dockerfile").write_text("FROM scratch\n")
    for cmd in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "first"],
                ["push", "-q", str(bare), "main"]):
        subprocess.run(["git", "-C", str(work), *cmd], check=True)
    sha = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    return bare, sha


def _fake_builds(monkeypatch, code_repo, *, tests_pass=True):
    """Git runs for real (from the local code repository); docker is answered here. Returns the docker calls and the
    statuses posted to GitLab."""
    from app.services import builder
    from app.services.code_host import RestGitLab

    docker: list[tuple] = []
    statuses: list[tuple] = []
    real = builder._exec

    async def fake_exec(argv, cwd, timeout):
        if argv[0] == "docker":
            docker.append(tuple(argv))
            if argv[1] == "run" and not tests_pass:
                return 1, "1 failed, 3 passed"
            return 0, "ok"
        return await real(argv, cwd, timeout)

    async def post_status(self, sha, state, name, description=""):
        statuses.append((sha, state, name))

    monkeypatch.setattr(builder, "_exec", fake_exec)
    monkeypatch.setattr(builder, "clone_url", lambda project: (str(code_repo[0]), "glpat-secret"))
    monkeypatch.setattr(RestGitLab, "post_status", post_status)
    builder._locks.clear()
    builder._slots = None
    return docker, statuses


def test_platform_build_replaces_jenkins(client, gitops):
    from app.db import get_conn
    from app.services import project_setup

    res = client.post("/api/projects/from-template", json=_own_ci_body(gitops))
    assert res.status_code == 200, res.text
    pid = res.json()["id"]
    with get_conn() as conn:
        cfg = json.loads(conn.execute("SELECT deploy_json FROM projects WHERE id = ?", (pid,)).fetchone()[0])
    assert cfg["ci"] == "builtin" and "jenkins_url" not in cfg and cfg["promote_job"] == "" and cfg["mr_job"] == ""
    assert project_setup.pipeline_files(cfg) == {}  # no Jenkinsfiles
    tools = client.get(f"/api/projects/{pid}/tools").json()
    assert not any(t["provider"] == "jenkins" for t in tools)

    preview = client.post("/api/projects/pipeline-preview", json=_own_ci_body(gitops)).json()
    assert preview["ci"] == "builtin" and preview["credential"] == ""
    assert [f["path"] for f in preview["files"]] == ["base/kustomization.yaml", "base/deployment.yaml",
                                                     "base/service.yaml"]
    assert [j["name"] for j in preview["jobs"]] == ["MR test", "CI", "Release"]

    status = _wait_setup(client, pid)
    steps = {s["id"]: s for s in status["steps"]}
    assert steps["jenkins"]["state"] == "skipped" and "builds itself" in steps["jenkins"]["detail"]
    assert steps["pipeline_mr"]["state"] == "skipped"
    assert steps["build"]["state"] in ("done", "failed")  # GitLab is not there in this test: it tried


def test_platform_ci_build_tests_builds_and_deploys(client, gitops, code_repo, monkeypatch):
    import asyncio

    from app.api.workspace import _load_project
    from app.services import builder, environments
    from app.services.deploy import deploy_config

    pid = client.post("/api/projects/from-template", json=_own_ci_body(gitops)).json()["id"]
    docker, _ = _fake_builds(monkeypatch, code_repo)
    project = _load_project(pid)
    cfg = deploy_config(project)
    build = builder._insert(pid, "ci", "main", code_repo[1], "CI")
    asyncio.run(builder._run(project, cfg, build, ordered=True))

    b = builder.get_build(pid, build["number"])
    tag = code_repo[1][:7]
    assert b["state"] == "success", b["log"]
    assert f"shop-app:{tag} built, deployed to dev" in b["detail"]
    assert "glpat-secret" not in b["log"]
    run = next(c for c in docker if c[1] == "run")
    assert "python:3.13-slim" in run and "--user" in run
    build_cmd = next(c for c in docker if c[1] == "build")
    assert build_cmd[build_cmd.index("-t") + 1] == f"shop-app:{tag}" and build_cmd.count("-t") == 1
    assert not [c for c in docker if c[1] == "push"]  # Docker as CD: the image stays here
    environments._snapshots.clear()
    assert environments.read_tag(cfg, "dev") == tag and environments.read_tag(cfg, "test") == ""

    # the Deployments page lists it
    status = client.get(f"/api/projects/{pid}/deploy").json()
    assert status["ci"] == "builtin" and status["builds"][0]["result"] == "SUCCESS"


def test_platform_mr_build_posts_its_status(client, gitops, code_repo, monkeypatch):
    import asyncio

    from app.api.workspace import _load_project
    from app.services import builder
    from app.services.deploy import deploy_config

    pid = client.post("/api/projects/from-template", json=_own_ci_body(gitops)).json()["id"]
    _, statuses = _fake_builds(monkeypatch, code_repo, tests_pass=False)
    project = _load_project(pid)
    build = builder._insert(pid, "mr", "feature/x", code_repo[1], "MR test")
    asyncio.run(builder._run(project, deploy_config(project), build, ordered=False))

    b = builder.get_build(pid, build["number"])
    assert b["state"] == "failed" and "test failed" in b["detail"]
    assert [s[1] for s in statuses] == ["running", "failed"] and {s[2] for s in statuses} == {"jarvis-ci"}
    assert "1 failed, 3 passed" in builder.log_for(pid, code_repo[1])  # what mr_get shows the agent


def test_platform_mr_build_shows_pending_at_once(client, gitops, code_repo, monkeypatch):
    """A new MR head gets its jarvis-ci status before the build has a slot: no "no CI" after a push."""
    import asyncio
    from types import SimpleNamespace

    from app.api.workspace import _load_project
    from app.services import builder, mr_ci

    pid = client.post("/api/projects/from-template", json=_own_ci_body(gitops)).json()["id"]
    _, statuses = _fake_builds(monkeypatch, code_repo)
    started = []
    monkeypatch.setattr(builder, "start_mr", lambda project, cfg, sha, branch: started.append((sha, branch)))
    mr_ci._started.clear()
    mr = SimpleNamespace(sha=code_repo[1], pipeline="none", source_branch="TDL-1-x")
    assert asyncio.run(mr_ci.test_head(_load_project(pid), mr))
    assert statuses == [(code_repo[1], "pending", "jarvis-ci")] and started == [(code_repo[1], "TDL-1-x")]
    assert not asyncio.run(mr_ci.test_head(_load_project(pid), mr))  # once per head


def test_dev_prompt_tells_what_ci_installs(client, gitops):
    from app.api.workspace import _load_project
    from app.services.deploy import deploy_config

    from app.services.agent_runner import ci_test_note

    pid = client.post("/api/projects/from-template", json=_own_ci_body(gitops)).json()["id"]
    note = ci_test_note(deploy_config(_load_project(pid)))
    assert "-r requirements.txt" in note and "python:3.13-slim" in note and "Put every package" in note
    old = ci_test_note({"pipeline": {"ctx": {"test_image": "python:3.13-slim",
                                              "test_command": "pip install -q --user pytest && python -m pytest -q"}}})
    assert "only the standard library" in old  # a project made before the command installed requirements.txt
    assert ci_test_note(None) == "" and ci_test_note({"pipeline": {"ctx": {"test_command": "true"}}}) == ""


def test_platform_release_moves_the_version(client, gitops, code_repo, monkeypatch, tmp_path):
    import asyncio

    from app.api.workspace import _load_project
    from app.services import deploy, environments

    pid = client.post("/api/projects/from-template", json=_own_ci_body(gitops)).json()["id"]
    _fake_builds(monkeypatch, code_repo)
    _set_version(gitops, tmp_path, "dev", "abc1234")
    environments._snapshots.clear()
    cfg = deploy.deploy_config(_load_project(pid))

    ok, title, out = asyncio.run(deploy.release(cfg, "test", "DEVOPS", 0))
    assert ok, out
    environments._snapshots.clear()
    assert environments.read_tag(cfg, "test") == "abc1234"
    ok, title, _ = asyncio.run(deploy.release(cfg, "test", "DEVOPS", 0))
    assert not ok and "already runs" in title
    ok, title, _ = asyncio.run(deploy.release(cfg, "staging", "DEVOPS", 0))
    assert ok
    environments._snapshots.clear()
    ok, title, _ = asyncio.run(deploy.release(deploy.deploy_config(_load_project(pid)), "production", "DEVOPS", 0))
    assert not ok and "needs approval" in title  # protected: rules as with Jenkins


@pytest.mark.skipif(not __import__("os").environ.get("JARVIS_REAL_DOCKER"),
                    reason="real Docker build and container: JARVIS_REAL_DOCKER=1")
def test_real_docker_build_and_deploy(client, gitops, tmp_path, monkeypatch):
    """The starter app, built for real by the platform's own CI and run by the Docker deployer (project DKTEST,
    127.0.0.1:30190). Removes its container and images afterwards."""
    import asyncio
    import time
    import urllib.request

    from app.api.workspace import _load_project
    from app.services import builder, docker_cd, environments, starter
    from app.services.code_host import RestGitLab
    from app.services.deploy import deploy_config

    bare, work = tmp_path / "code.git", tmp_path / "code"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    for path, text in starter.files("Docker test", "DKTEST", 8080, "/health", "builtin").items():
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text(text)
    for cmd in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "starter"],
                ["push", "-q", str(bare), "main"]):
        subprocess.run(["git", "-C", str(work), *cmd], check=True)
    sha = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    body = _own_ci_body(gitops)
    body.update(key="DKTEST", name="Docker test")
    body["slots"]["cd"]["values"].update(bind_address="127.0.0.1", node_ports="30190-30199",
                                         env_url_template="http://127.0.0.1:{node_port}")
    pid = client.post("/api/projects/from-template", json=body).json()["id"]

    async def no_status(self, sha, state, name, description=""):
        return None

    monkeypatch.setattr(builder, "clone_url", lambda project: (str(bare), ""))
    monkeypatch.setattr(RestGitLab, "post_status", no_status)
    builder._locks.clear()
    builder._slots = None
    try:
        project = _load_project(pid)
        build = builder._insert(pid, "ci", "main", sha, "CI")
        asyncio.run(builder._run(project, deploy_config(project), build, ordered=True))
        b = builder.get_build(pid, build["number"])
        assert b["state"] == "success", b["log"][-3000:]
        environments._snapshots.clear()
        states = asyncio.run(docker_cd.reconcile(project, deploy_config(project)))
        assert states["dev"]["state"] == "running", states
        for _ in range(20):
            try:
                with urllib.request.urlopen("http://127.0.0.1:30190/health", timeout=2) as r:
                    health = json.loads(r.read())
                break
            except OSError:
                time.sleep(0.5)
        assert health == {"status": "ok", "env": "dev", "version": sha[:7]}
    finally:
        subprocess.run(["docker", "rm", "-f", "jarvis-dktest-dev"], capture_output=True)
        subprocess.run(["docker", "rmi", f"dktest-app:{sha[:7]}"], capture_output=True)


def test_the_dev_template_gives_the_tester_a_browser_by_default():
    """Found in the QB trial: without a browser the TESTER passed UI criteria of a page whose script did not parse."""
    from app.project_templates import TEMPLATES

    slot = next(s for s in TEMPLATES["dev"]["slots"] if s["id"] == "browser")
    assert not slot["required"] and slot["default"] == "playwright"
    assert slot["providers"][0]["mcp"]["roles"] == ["TESTER", "PENTEST"]
    from app.project_templates import public

    on_form = next(s for s in public(TEMPLATES["dev"])["slots"] if s["id"] == "browser")
    assert on_form["default"] == "playwright"  # the form picks it at first
    pv = next(s for s in TEMPLATES["pv"]["slots"] if s["id"] == "browser")
    assert pv["providers"][0] is slot["providers"][0]  # one definition for both templates


def _prompt(monkeypatch, role: str, mcps: list[dict]) -> str:
    """The system prompt _run_llm_agent builds for this role (the model is not called)."""
    import asyncio

    from app.services import agent_runner
    from app.services.agent_runner import TurnContext

    seen: dict[str, str] = {}

    async def fake_turn(**kw):
        seen["prompt"] = kw["system_prompt"]
        raise RuntimeError("stop here")

    class Code:
        default_branch = "main"

    monkeypatch.setattr(agent_runner, "run_graph_turn", fake_turn)
    deploy = {"ci": "builtin", "envs": [{"name": "dev", "url": "http://192.168.67.1:30160", "auto_deploy": True,
                                         "qa": False, "promote_from": "", "protected": False, "approver_roles": []}],
              "pipeline": {"ctx": {}}}
    ctx = TurnContext(jira=None, jira_key="QB", server=None, role=role, code=Code(), deploy=deploy,
                      enabled_mcps=mcps, project_id="p1", thread_key="QB-1")
    cfg = {"role": role, "display_name": role.title(), "model": "scripted", "system_prompt": ""}
    try:
        asyncio.run(agent_runner._run_llm_agent(project={"id": "p1", "name": "QB Todo"}, issue=None, history=[], user_message="go",
                                                agent_cfg=cfg, ctx=ctx))
    except RuntimeError:
        pass
    return seen["prompt"]


def test_tester_and_dev_prompts_say_how_a_web_page_is_checked(monkeypatch):
    browser = {"name": "Playwright MCP", "url": "http://127.0.0.1:8931/mcp", "tool_schemas": [{"name": "x"}],
               "discovered_tools": [], "allowed_tools": []}
    blind = _prompt(monkeypatch, "TESTER", [])
    assert "node --check" in blind and "not verified (no browser)" in blind
    seeing = _prompt(monkeypatch, "TESTER", [browser])
    assert "UI criteria count only when you did them in the browser" in seeing and "no browser" not in seeing
    dev = _prompt(monkeypatch, "DEV", [])
    assert "node --check" in dev and "does not show the page works" in dev


def test_penpots_guide_and_tool_descriptions_reach_the_model_long_enough():
    from app.services import agent_runner

    long = "d" * 1800
    penpot = {"name": "Penpot MCP", "tool_schemas": [
        {"name": n, "description": long, "inputSchema": {"type": "object", "properties": {}}}
        for n in ("high_level_overview", "penpot_api_info", "execute_code", "export_shape")]}
    other = {"name": "Jira MCP", "tool_schemas": [
        {"name": "getJiraIssue", "description": long, "inputSchema": {"type": "object", "properties": {}}}]}
    specs = {s["function"]["name"]: s["function"] for s in agent_runner.mcp_function_specs([penpot, other])}
    # the limits are keyed by the names the agent really calls
    assert set(agent_runner.MCP_OUTPUT_LIMITS) <= set(specs)
    assert agent_runner.MCP_OUTPUT_LIMITS["penpot__high_level_overview"] >= 30_000  # the guide is ~29 400 characters
    assert long in specs["penpot__execute_code"]["description"]  # not cut at 1000
    assert len(specs["jira__getJiraIssue"]["description"]) == 1000  # other MCPs keep the short description


def test_penpots_guide_is_fetched_whole_and_its_failures_count_as_failures(monkeypatch):
    import asyncio

    from app.services import agent_runner
    from app.services.agent_runner import TurnContext

    guide = "g" * 29_430
    limits: list = []

    async def fake_call(mcp, tool_name, args, limit=6000):
        limits.append((tool_name, limit))
        if tool_name == "execute_code":
            return True, "Tool execution failed: Error: Cannot set property width which has only a getter", []
        text = guide if tool_name == "high_level_overview" else "j" * 9000
        return True, text if limit is None else text[:limit], []

    monkeypatch.setattr(agent_runner, "call_mcp_tool_full", fake_call)
    penpot = {"name": "Penpot MCP", "url": "http://127.0.0.1:4401/mcp", "tool_schemas": [
        {"name": n, "description": n, "inputSchema": {"type": "object", "properties": {}}}
        for n in ("high_level_overview", "execute_code")]}
    browser = {"name": "Playwright MCP", "url": "http://127.0.0.1:8931/mcp", "tool_schemas": [
        {"name": "browser_snapshot", "description": "x", "inputSchema": {"type": "object", "properties": {}}}]}
    ctx = TurnContext(jira=None, jira_key="QD", server=None, role="BA", enabled_mcps=[penpot, browser])

    def run(name, args):
        return asyncio.run(agent_runner._execute_tool(name, args, ctx))

    ok, _, out = run("penpot__high_level_overview", {})
    assert ok and out == guide  # whole: the graph cuts it at its own 32 000, not 6000 here
    ok, summary, out = run("penpot__execute_code", {"code": "shape.width = 5"})
    assert not ok  # shown as ERR in the thread, not OK
    assert "\nHint: That property is read-only. Size: shape.resize(w, h)" in out  # and the model is told the fix
    ok, _, out = run("playwright__browser_snapshot", {})
    assert ok and len(out) == 6000  # other MCPs keep the old cut
    assert limits == [("high_level_overview", None), ("execute_code", 6000), ("browser_snapshot", 6000)]


# Errors as Penpot 2.18 gives them (from a BA's log and from probing it), and a word of the fix each must point to.
_PENPOT_ERRORS = [
    ("Tool execution failed: Error: Error handling task: [PENPOT PLUGIN] Value not valid: Font weight '500' not "
     "supported for the current font. Supported weights: 200, 300, 400, 600, 700, 900. Code: :fontWeight", '"600"'),
    ("Cannot set property width of #<$G__27818$$> which has only a getter", "resize(w, h)"),
    ("Cannot add property strokeWidthTop, object is not extensible", "s.strokes = ["),
    ("[PENPOT PLUGIN] Value not valid: :rect. Code: :appendChild", "Only boards and groups take children"),
    ("[PENPOT PLUGIN] Value not valid: :text. Code: :appendChild", "Only boards and groups take children"),
    ("[PENPOT PLUGIN] Value not valid: . Code: :name", "non-empty string"),
    ("Tool execution failed: Error: Error handling task: [PENPOT PLUGIN] Value not valid. Code: :createText",
     "createText(text) takes one non-empty string"),
    ("Tool execution failed: Error: Error handling task: Cannot set properties of null (setting 'name')",
     'createText("") returns null'),
    ("Tool execution failed: Error: Error handling task: Cannot read properties of undefined (reading 'id')",
     "Variables do not survive between execute_code calls"),
    ("Tool execution failed: Error: Error handling task: storage.set is not a function", "plain object"),
    ("Tool execution failed: Error: Unexpected error sending task response: plugin sendMessage: the message could "
     "not be cloned. Ensure the message does not contain functions", "do not draw those shapes again"),
    ("Tool execution failed: Error: Error handling task: Permission user:read is not granted", "penpot.root"),
    ("Tool execution failed: Error: No Penpot sessions are connected. Please connect the Penpot MCP plugin and "
     "retry.", "bridge"),
    ("[PENPOT PLUGIN] Value not valid. Code: :layoutChild", "look up layoutChild"),  # no hint of its own
]


@pytest.mark.parametrize("error,fix", _PENPOT_ERRORS)
def test_a_failed_penpot_call_says_how_to_fix_it(error, fix):
    from app.services.agent_runner import penpot_hint

    hint = penpot_hint(error)
    assert hint.startswith("\nHint: ") and fix in hint
    assert hint.count("Hint:") == 1  # one error, one fix


def test_a_penpot_error_without_a_known_fix_gets_no_hint():
    from app.services.agent_runner import penpot_hint

    assert penpot_hint("Tool execution failed: Error: Error handling task: Unexpected token ')'") == ""


def test_the_ba_gets_the_penpot_cheat_sheet_only_with_the_penpot_mcp(monkeypatch):
    penpot = {"name": "Penpot MCP", "url": "http://127.0.0.1:4401/mcp", "discovered_tools": ["execute_code"],
              "allowed_tools": [], "tool_schemas": [
                  {"name": "execute_code", "description": "run JS", "inputSchema": {"type": "object", "properties": {}}}]}
    with_penpot = _prompt(monkeypatch, "BA", [penpot])
    for fact in ('createText("Label") needs a non-empty string', '"500" fails', "shape.resize(w, h)",
                 "Fills and strokes are replaced whole", "penpotUtils.setParentXY", "storage",
                 'storage["<ISSUE-KEY>"]', "within one turn only", "find your boards by name"):
        assert fact in with_penpot, fact
    assert "Penpot API facts" not in _prompt(monkeypatch, "BA", [])


def test_agents_are_told_a_new_project_may_have_no_spec_yet():
    from app.services.agent_runner import TurnContext, spec_flow

    ctx = TurnContext(jira=None, jira_key="QD", server=None)
    po = spec_flow("PO", "QD-1-expenses", ctx)
    assert "`ls docs/spec` first" in po and "no spec yet, go on without it" in po
    ba = spec_flow("BA", "QD-1-expenses", ctx)
    assert "create it, and docs/spec/changelog.md, when they are missing" in ba


def test_ci_counts_only_the_platforms_own_statuses():
    import asyncio

    from app.services import builder
    from app.services.code_host import CI_STATUS_NAMES, RestGitLab

    assert builder.STATUS_NAME in CI_STATUS_NAMES
    gl = RestGitLab({"id": "p", "git_mode": "gitlab", "git_base_url": "http://gitlab", "git_project_path": "q/q",
                     "git_token": "t", "git_default_branch": "main", "jira_project_key": "Q"})
    auto_devops = [{"name": n, "status": "pending", "created_at": "2"}
                   for n in ("build", "test", "code_quality", "container_scanning", "semgrep-sast", "secret_detection")]

    def ci(statuses):
        async def req(method, url, **kw):
            return statuses
        gl._req = req
        return asyncio.run(gl._pipeline("abc"))

    # the company GitLab: Auto DevOps on, no runner, jarvis-ci green -> green
    assert ci([{"name": "jarvis-ci", "status": "success", "created_at": "1"}, *auto_devops]) == "success"
    assert ci(auto_devops) == "none"  # no result of the platform's yet
    assert ci([{"name": "jarvis-ci", "status": "running", "created_at": "1"},
               {"name": "jarvis-ci", "status": "failed", "created_at": "3"}, *auto_devops]) == "failed"
    assert ci([{"name": "jenkins-ci", "status": "running", "created_at": "1"}]) == "running"
