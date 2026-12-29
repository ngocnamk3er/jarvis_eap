from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


def fake_sandboxes(monkeypatch, root: Path) -> None:
    """Sandboxes for the tests: each server's workspace is a folder under `root` and commands run there in bash.
    The real sandbox (a pod through the router) is tested on its own below."""
    import subprocess

    from app.services import sandbox

    def ws(server):
        d = root / server["id"]
        d.mkdir(parents=True, exist_ok=True)
        return d

    async def run(server, command, timeout_seconds=30, env=None):
        p = subprocess.run(["bash", "-c", command], cwd=ws(server), capture_output=True, text=True,
                           timeout=timeout_seconds, env={"PATH": "/usr/bin:/bin", **(env or {})})
        return p.returncode, p.stdout, p.stderr

    async def write_file(server, rel_path, data):
        target = ws(server) / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    monkeypatch.setattr(sandbox, "run", run)
    monkeypatch.setattr(sandbox, "write_file", write_file)


@pytest.fixture()
def client(tmp_path: Path, monkeypatch):
    from app.config import settings

    fake_sandboxes(monkeypatch, tmp_path / "sandboxes")
    settings.llm_api_key = ""  # no model: tests that need an agent script it (_script)
    settings.start_workspaces_on_create = False
    settings.mr_watch_seconds = 0  # no background merge request watcher
    settings.docker_cd_seconds = 0  # no background Docker deployer
    settings.orchestrator_seconds = 0  # no background orchestrator watcher
    from app.main import app
    from tests.demo_seed import seed_demo_project

    with TestClient(app) as c:
        seed_demo_project()  # a new platform has no projects; these tests work on the old Pay-Core demo
        yield c


def _seed(client):
    pid = client.get("/api/projects").json()[0]["id"]
    members = {m["role"]: m for m in client.get(f"/api/projects/{pid}/members").json()}
    servers = client.get(f"/api/servers?project_id={pid}").json()
    return pid, members, servers


def test_commands_run_only_in_sandboxes(client):
    pid, _, servers = _seed(client)
    assert {s["exec_mode"] for s in servers} == {"sandbox"} and {s["scope"] for s in servers} == {"personal"}

    personal = servers[0]
    res = client.post(f"/api/servers/{personal['id']}/exec", json={"command": "echo hello_jarvis"}).json()
    assert res["exit_code"] == 0 and "hello_jarvis" in res["stdout"]

    guarded = client.post("/api/servers", json={"project_id": pid, "name": "ro", "owner_member_id": "mem_devops",
                                                "read_only": True}).json()
    blocked = client.post(f"/api/servers/{guarded['id']}/exec", json={"command": "rm -rf /tmp/fake"}).json()
    assert blocked["blocked"] is True and blocked["exit_code"] == 126

    # a row from before sandboxes were the only kind runs nothing
    from app.db import get_conn

    with get_conn() as conn:
        conn.execute("UPDATE servers SET exec_mode = 'local' WHERE id = ?", (personal["id"],))
    res = client.post(f"/api/servers/{personal['id']}/exec", json={"command": "echo hi"}).json()
    assert res["exit_code"] == 1 and "not a sandbox" in res["stderr"] and not res["stdout"]


def test_project_is_linked_to_mock_jira_and_token_is_never_returned(client):
    pid, _, _ = _seed(client)
    cfg = client.get(f"/api/projects/{pid}/jira").json()
    assert cfg["jira_mode"] == "mock" and cfg["jira_project_key"] == "PAY"
    assert cfg["status_map"]["TESTER"] == "In QA"

    cfg = client.put(
        f"/api/projects/{pid}/jira",
        json={"jira_mode": "cloud", "jira_base_url": "https://x.atlassian.net", "jira_email": "a@b.c", "jira_api_token": "secret"},
    ).json()
    assert cfg["has_token"] is True and "secret" not in str(cfg)
    # An empty token on a later save keeps the stored one.
    cfg = client.put(f"/api/projects/{pid}/jira", json={"jira_mode": "mock", "jira_api_token": ""}).json()
    assert cfg["has_token"] is True and cfg["jira_mode"] == "mock"


def test_issues_come_from_jira(client):
    pid, _, _ = _seed(client)
    data = client.get(f"/api/projects/{pid}/issues").json()
    assert data["mode"] == "mock" and data["jira_key"] == "PAY"
    keys = {i["key"] for i in data["issues"]}
    assert {"PAY-412", "PAY-415", "PAY-409", "PAY-405", "PAY-418"} <= keys

    created = client.post(f"/api/projects/{pid}/issues", json={"summary": "Webhook signature check"}).json()
    assert created["key"] == "PAY-419" and created["status"] == "Backlog"

    moved = client.post(f"/api/projects/{pid}/issues/PAY-419/transition", json={"status": "In Progress"}).json()
    assert moved["status"] == "In Progress"
    bad = client.post(f"/api/projects/{pid}/issues/PAY-419/transition", json={"status": "Nope"})
    assert bad.status_code == 502


def test_ticket_thread_handoff_moves_the_jira_issue(client, monkeypatch):
    pid, members, servers = _seed(client)
    personal = next(s for s in servers if s["owner_member_id"] == members["DEV"]["id"])

    async def tester(ctx, issue, tool):
        await tool("jira_get_issue", {"key": issue.key})
        await tool("jira_comment", {"key": issue.key, "body": "QA check: PASSED"})

    seen = _script(monkeypatch, {"TESTER": tester})

    # Migrated history from the old per-ticket chat is in the PAY-412 thread.
    assert client.get(f"/api/projects/{pid}/threads/PAY-412/messages").json()[0]["role"] == "BA"

    chat = client.post(
        f"/api/projects/{pid}/threads/PAY-412/chat",
        json={"sender_member_id": members["DEV"]["id"], "message": "@tester please verify", "target_server_id": personal["id"]},
    ).json()
    assert chat["active_role"] == "TESTER"
    # the tester works in its own sandbox, not in the one the DEV was looking at
    assert chat["switched_server_id"] == next(s["id"] for s in servers if s["owner_member_id"] == members["TESTER"]["id"])
    assert seen[0]["server"] == chat["switched_server_id"]
    assert chat["issue"]["status"] == "In QA"
    assert [m["sender_type"] for m in chat["messages"]] == ["human", "agent"]
    tools = [tc["tool"] for tc in chat["messages"][-1]["tool_calls"]]
    assert tools[:1] == ["jira_transition"]  # the ticket moves when the work arrives, before the agent acts on it

    issue = client.get(f"/api/projects/{pid}/issues/PAY-412").json()
    assert issue["status"] == "In QA" and "QA check" in issue["comments"][-1]["body"]

    threads = {t["thread_key"]: t for t in client.get(f"/api/projects/{pid}/threads").json()}
    assert threads["PAY-412"]["active_role"] == "TESTER"


def test_without_a_model_the_agent_says_how_to_set_one(client):
    pid, members, _ = _seed(client)
    chat = client.post(
        f"/api/projects/{pid}/threads/_project/chat",
        json={"sender_member_id": members["DEV"]["id"], "message": "what is open?"},
    ).json()
    assert chat["issue"] is None
    assert chat["active_role"] == "PM"  # the project thread is the coordinator's
    reply = chat["messages"][-1]
    assert "LLM_API_KEY" in reply["content"] and not reply["tool_calls"]  # no scripted stand-in runs anything


def test_mcps_only_for_services_outside_the_server(client):
    pid, members, _ = _seed(client)
    names = set()
    for m in members.values():
        names |= {x["name"] for x in client.get(f"/api/mcps?member_id={m['id']}").json()}
    assert not names & {
        "Docker Compose MCP", "Postgres MCP", "Postman / API MCP",
        "Kubernetes MCP", "ArgoCD MCP", "Prometheus MCP",
        "GitHub / GitLab MCP",  # the code host (mr_* tools) replaces it
    }
    for m in members.values():  # every agent works Jira through the Jira MCP (the Tech Lead is a person, no agent)
        if m["role"] == "TECH_LEAD":
            continue
        jira = next(x for x in client.get(f"/api/mcps?member_id={m['id']}").json() if x["name"] == "Jira MCP")
        assert jira["enabled"] and jira["url"].endswith(f"/mcp/jira/{pid}")


def test_agent_tools_by_mode_and_role():
    from app.services.agent_runner import _openai_tool_specs

    jira_mcp = {"name": "Jira MCP", "allowed_tools": [], "discovered_tools": [],
                "tool_schemas": [{"name": "getJiraIssue", "description": "Get a work item",
                                  "inputSchema": {"type": "object", "properties": {"issueIdOrKey": {"type": "string"}}}}]}

    def names(mode, role="TESTER", has_code=True, mcps=(jira_mcp,)):
        return [t["function"]["name"] for t in _openai_tool_specs(list(mcps), "PAY", mode, role, has_code)]

    jira = ["jira__getJiraIssue"]  # Jira comes from the Jira MCP, one function per tool, with its schema
    read_mrs = ["mr_list", "mr_get"]
    assert names("ticket") == ["bash", *read_mrs, "handoff", *jira]
    assert names("project") == ["bash", *read_mrs, *jira]
    assert names("orchestrator", "PM") == [*read_mrs, "delegate", *jira]  # coordinator: no shell
    assert names("ticket", "TESTER", has_code=False) == ["bash", "handoff", *jira]
    undiscovered = {"name": "Figma MCP", "allowed_tools": [], "discovered_tools": ["get_file"], "tool_schemas": []}
    assert names("ticket", mcps=(jira_mcp, undiscovered))[-1] == "call_mcp_tool"  # only for servers never listed

    dev = names("ticket", "DEV")
    assert "bash" in dev and "mr_create" in dev and "mr_review" not in dev
    reviewer = names("ticket", "REVIEWER")
    assert "bash" not in reviewer and "mr_create" not in reviewer  # reviews, never writes code
    assert {"mr_diff", "repo_read_file", "mr_review", "handoff"} <= set(reviewer)
    assert not any("merge" in n for n in dev + reviewer)  # no agent can merge


def test_history_keeps_colleagues_apart():
    from app.services.agent_runner import history_messages

    history = [
        {"sender_type": "human", "sender_name": "Nam", "role": "DEV", "content": "do it", "tool_calls": []},
        {"sender_type": "agent", "sender_name": "Dev Agent", "role": "DEV", "content": "code done",
         "tool_calls": [{"summary": "srv: $ pytest"}]},
        {"sender_type": "system", "sender_name": "Platform", "role": "DEV", "content": "handed off", "tool_calls": []},
        {"sender_type": "agent", "sender_name": "QA Agent", "role": "TESTER", "content": "tests pass", "tool_calls": []},
    ]
    as_tester = history_messages(history, "TESTER")
    assert [m["role"] for m in as_tester] == ["user", "user", "user", "assistant"]
    assert as_tester[1]["content"].startswith("[colleague Dev Agent (DEV agent)]") and "pytest" in as_tester[1]["content"]
    assert as_tester[2]["content"].startswith("[platform note]")
    as_dev = history_messages(history, "DEV")
    assert as_dev[1] == {"role": "assistant", "content": "code done"}


def test_cloud_client_requests(monkeypatch):
    from app.services import jira_client
    from app.services.jira_client import JiraError, RestJira, _adf_to_text

    project = {
        "jira_mode": "cloud", "jira_base_url": "https://acme.atlassian.net/", "jira_project_key": "pay",
        "jira_email": "bot@acme.io", "jira_api_token": "t",
    }
    jira = RestJira(project)
    calls = []

    async def fake_req(method, path, **kw):
        calls.append((method, path, kw))
        if path == "/search/jql":
            return {"issues": [{"key": "PAY-1", "fields": {
                "summary": "S", "status": {"name": "To Do", "statusCategory": {"key": "new"}},
                "description": {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "hello"}]}]},
            }}]}
        if path.endswith("/transitions") and method == "GET":
            return {"transitions": [{"id": "21", "name": "Start", "to": {"name": "In Progress"}}]}
        return {}

    monkeypatch.setattr(jira, "_req", fake_req)
    issues = asyncio.run(jira.search('status = "To Do"'))
    assert calls[0][1] == "/search/jql"
    assert calls[0][2]["json"]["jql"] == 'project = "PAY" AND (status = "To Do") ORDER BY updated DESC'
    assert issues[0].description == "hello" and issues[0].status_category == "todo"
    assert issues[0].url == "https://acme.atlassian.net/browse/PAY-1"

    assert asyncio.run(jira.transition("PAY-1", "in progress")) == "In Progress"
    assert calls[-1][2]["json"] == {"transition": {"id": "21"}}
    with pytest.raises(JiraError):
        asyncio.run(jira.get("OTHER-1"))  # outside the linked project

    assert _adf_to_text(jira_client._text_to_adf("a\nb")).strip() == "a\nb"
    with pytest.raises(JiraError):
        RestJira({**project, "jira_email": ""})


# ---------------------------------------------------------------- handoffs and coordination
#
# A scripted stand-in for the LLM agent: each role's behaviour is a function that may call the real tools
# (handoff, delegate) through the real TurnContext, so the platform logic under test is the real one.

def _script(monkeypatch, behaviours):
    from app.api import workspace
    from app.services.agent_runner import _execute_tool

    seen = []

    async def fake_turn(*, project, issue, history, user_message, agent_cfg, ctx):
        seen.append({"role": agent_cfg["role"], "mode": ctx.mode, "thread": issue.key if issue else "_project",
                     "message": user_message, "server": ctx.server["id"] if ctx.server else None})
        act = behaviours.get(agent_cfg["role"])
        text = f"{agent_cfg['role']} done"
        if act:
            text = await act(ctx, issue, lambda name, args: _execute_tool(name, args, ctx)) or text
        return text, [], "fake"

    monkeypatch.setattr(workspace, "run_agent_turn", fake_turn)
    return seen


def test_safe_handoff_chains_and_devops_waits_for_approval(client, monkeypatch):
    pid, members, _ = _seed(client)

    async def dev(ctx, issue, tool):
        await tool("handoff", {"role": "TESTER", "summary": "Added src/webhook.py; run pytest tests/"})

    async def tester(ctx, issue, tool):
        await tool("handoff", {"role": "DEVOPS", "summary": "All tests pass on TEST"})

    seen = _script(monkeypatch, {"DEV": dev, "TESTER": tester})
    chat = client.post(f"/api/projects/{pid}/threads/PAY-418/chat",
                       json={"sender_member_id": members["DEV"]["id"], "message": "implement it"}).json()

    # DEV ran, TESTER started on its own in its own sandbox, DEVOPS did not start
    assert [(x["role"], x["server"]) for x in seen] == [("DEV", "srv_u_nam"), ("TESTER", "srv_u_minh")]
    assert "Added src/webhook.py" in seen[1]["message"]
    assert [m["sender_type"] for m in chat["messages"]] == ["human", "agent", "system", "agent", "system"]
    assert chat["issue"]["status"] == "In QA"
    assert chat["pending_handoff"]["role"] == "DEVOPS" and chat["pending_handoff"]["from_role"] == "TESTER"
    thread = next(t for t in client.get(f"/api/projects/{pid}/threads").json() if t["thread_key"] == "PAY-418")
    assert thread["pending_handoff"]["role"] == "DEVOPS"

    approved = client.post(f"/api/projects/{pid}/threads/PAY-418/handoff/approve",
                           json={"sender_member_id": members["DEVOPS"]["id"]}).json()
    assert seen[-1]["role"] == "DEVOPS" and seen[-1]["server"] == "srv_u_huy"
    assert "approved by Huy Vo" in seen[-1]["message"]
    assert approved["issue"]["status"] == "Ready for Release" and approved["pending_handoff"] is None
    assert client.post(f"/api/projects/{pid}/threads/PAY-418/handoff/approve",
                       json={"sender_member_id": members["DEVOPS"]["id"]}).status_code == 404


def test_handoff_can_be_dismissed_and_chains_are_bounded(client, monkeypatch):
    pid, members, _ = _seed(client)

    async def ping_pong(ctx, issue, tool):  # DEV and TESTER keep handing the ticket back and forth
        await tool("handoff", {"role": "TESTER" if ctx.role == "DEV" else "DEV", "summary": "your turn"})

    seen = _script(monkeypatch, {"DEV": ping_pong, "TESTER": ping_pong})
    chat = client.post(f"/api/projects/{pid}/threads/PAY-415/chat",
                       json={"sender_member_id": members["DEV"]["id"], "message": "go"}).json()
    assert len(seen) == 3  # MAX_CHAIN
    assert "automatic handoffs" in chat["pending_handoff"]["reason"]

    dismissed = client.post(f"/api/projects/{pid}/threads/PAY-415/handoff/dismiss",
                            json={"sender_member_id": members["PM"]["id"]}).json()
    assert dismissed["pending_handoff"] is None and "dismissed" in dismissed["messages"][0]["content"]


def test_handoff_tool_rules():
    from app.services.agent_runner import TurnContext, _execute_tool

    ctx = TurnContext(jira=None, jira_key="PAY", server=None, role="DEV", mode="ticket")
    ok, _, _ = asyncio.run(_execute_tool("handoff", {"role": "DEV", "summary": "x"}, ctx))
    assert not ok  # not to itself
    ok, _, _ = asyncio.run(_execute_tool("handoff", {"role": "TESTER", "summary": ""}, ctx))
    assert not ok  # a summary is required
    project_ctx = TurnContext(jira=None, jira_key="PAY", server=None, role="DEV", mode="project")
    ok, _, _ = asyncio.run(_execute_tool("handoff", {"role": "TESTER", "summary": "x"}, project_ctx))
    assert not ok and project_ctx.handoff is None


def test_coordinator_delegates_per_ticket_and_gates_devops(client, monkeypatch):
    pid, members, _ = _seed(client)
    results = []

    async def pm(ctx, issue, tool):
        results.append(await tool("delegate", {"role": "DEV", "issue_key": "PAY-412", "objective": "finish retry",
                                               "output": "files + tests", "boundaries": "only PAY-412 files"}))
        results.append(await tool("delegate", {"role": "DEVOPS", "issue_key": "PAY-405", "objective": "roll out",
                                               "output": "pods", "boundaries": "staging only"}))
        results.append(await tool("delegate", {"role": "DEV", "issue_key": "PAY-999", "objective": "x",
                                               "output": "x", "boundaries": "x"}))
        results.append(await tool("delegate", {"role": "BA", "issue_key": "PAY-415", "objective": "spec",
                                               "output": "spec", "boundaries": "none"}))
        return "coordinated"

    async def dev(ctx, issue, tool):
        return f"DEV finished {issue.key}"

    seen = _script(monkeypatch, {"PM": pm, "DEV": dev})
    chat = client.post(f"/api/projects/{pid}/threads/_project/chat",
                       json={"sender_member_id": members["PO"]["id"], "message": "push the sprint forward"}).json()

    assert seen[0]["role"] == "PM" and seen[0]["mode"] == "orchestrator" and seen[0]["server"] is None
    assert seen[1] == {"role": "DEV", "mode": "ticket", "thread": "PAY-412", "server": "srv_u_nam",
                       "message": seen[1]["message"]}
    assert "Objective: finish retry" in seen[1]["message"] and "Boundaries: only PAY-412 files" in seen[1]["message"]
    assert results[0][0] and results[0][2] == "DEV finished PAY-412"  # the agent's reply goes back to the coordinator
    assert "waiting for approval" in results[1][1]
    assert not results[2][0]  # unknown ticket
    assert not results[3][0] and "limit" in results[3][1].lower()  # 3 delegations per turn
    assert [x["role"] for x in seen] == ["PM", "DEV"]  # DEVOPS never started
    assert chat["messages"][-1]["content"] == "coordinated"

    pay412 = client.get(f"/api/projects/{pid}/threads/PAY-412/messages").json()
    assert pay412[-2]["sender_type"] == "system" and "delegated" in pay412[-2]["content"]
    assert pay412[-1]["content"] == "DEV finished PAY-412"
    threads = {t["thread_key"]: t for t in client.get(f"/api/projects/{pid}/threads").json()}
    assert threads["PAY-405"]["pending_handoff"]["role"] == "DEVOPS"
    assert threads["PAY-405"]["active_role"] == "PM"  # held by the coordinator until someone approves


# ---------------------------------------------------------------- code review: branch → MR → CI → review → human merge



def test_gitlab_client_requests(monkeypatch, client):
    from app.services.code_host import CodeHostError, RestGitLab, _record

    pid = client.get("/api/projects").json()[0]["id"]
    project = {"id": pid, "git_mode": "gitlab", "git_base_url": "http://gitlab:8929/", "git_project_path": "/demo/pay/",
               "git_token": "t", "git_default_branch": "main", "jira_project_key": "PAY"}
    gl = RestGitLab(project)
    assert gl.api == "http://gitlab:8929/api/v4/projects/demo%2Fpay" and gl.remote_url == "http://gitlab:8929/demo/pay.git"
    calls = []
    state = {"mr": "opened", "diffs": [{"new_path": "app.py"}]}

    async def fake_req(method, url, **kw):
        calls.append((method, url, kw))
        if url.startswith("/repository/branches/"):
            return {"commit": {"id": "abc123"}}
        if url == "/repository/compare":
            assert kw["params"] == {"from": "main", "to": kw["params"]["to"]}
            return {"commits": [], "diffs": state["diffs"]}
        if url == "/merge_requests" and method == "GET":
            return []
        if url == "/merge_requests" and method == "POST":
            return {"iid": 7, **kw["json"], "state": "opened", "sha": "abc123", "web_url": "http://gitlab/7",
                    "author": {"username": "jarvis-agent"}}
        if url == "/merge_requests/7":
            return {"iid": 7, "title": "PAY-1: x", "source_branch": "PAY-1-x", "target_branch": "main",
                    "state": state["mr"], "sha": "abc123", "merged_by": {"username": "lead"}}
        if url.endswith("/statuses"):
            # Auto DevOps jobs no runner picks up stay pending; only the platform's own CI counts
            return [{"name": "jenkins-ci", "status": "running", "created_at": "1"},
                    {"name": "jenkins-ci", "status": "success", "created_at": "2"},
                    *({"name": n, "status": "pending", "created_at": "3"} for n in ("build", "test", "secret_detection"))]
        if url.endswith("/approvals"):
            return {"approved_by": [{"user": {"username": "lead"}}]}
        return []

    monkeypatch.setattr(gl, "_req", fake_req)
    mr = asyncio.run(gl.create_mr("PAY-1-x", "PAY-1: x", "d", "Dev Agent", "PAY-1"))
    post = next(c for c in calls if c[0] == "POST")
    assert post[2]["json"]["target_branch"] == "main" and post[2]["json"]["remove_source_branch"] is False
    assert mr.iid == 7 and mr.pipeline == "success" and mr.approved_by == ["lead"] and mr.issue_key == "PAY-1"
    # the list shows the review state too (its badges), without the notes themselves
    listed = asyncio.run(gl._to_mr({"iid": 7, "title": "PAY-1: x", "source_branch": "PAY-1-x", "target_branch": "main",
                                    "state": "opened", "sha": "abc123"}, detail=False))
    assert listed.approved_by == ["lead"] and listed.notes == [] and listed.pipeline_log == ""

    with pytest.raises(CodeHostError):
        asyncio.run(gl.merge(7, "someone"))  # merging happens in GitLab, by a maintainer
    with pytest.raises(CodeHostError):
        asyncio.run(gl.create_mr("main", "t", "d", "a", ""))
    # a branch whose commits are all on main already (or that has none) would make an empty MR, its CI an old
    # commit's green: refused, and nothing is posted
    state["diffs"], posts = [], len([c for c in calls if c[0] == "POST"])
    with pytest.raises(CodeHostError, match="nothing to merge"):
        asyncio.run(gl.create_mr("PAY-2-y", "PAY-2: y", "d", "Dev Agent", "PAY-2"))
    assert len([c for c in calls if c[0] == "POST"]) == posts
    assert asyncio.run(gl.changed_file_count("PAY-2-y")) == 0
    assert "nothing to review" in asyncio.run(gl.diff(7))  # an empty MR's diff says so to the reviewer

    assert asyncio.run(gl.sync()) == []  # still open
    state["mr"] = "merged"
    merged = asyncio.run(gl.sync())
    assert [m.iid for m in merged] == [7] and merged[0].issue_key == "PAY-1"
    assert asyncio.run(gl.sync()) == []  # reported once

    with pytest.raises(CodeHostError):
        RestGitLab({**project, "git_token": ""})


def test_gitlab_token_reaches_git_but_not_the_browser(client):
    from app.services.code_host import git_env

    pid = client.get("/api/projects").json()[0]["id"]
    cfg = client.put(f"/api/projects/{pid}/code", json={
        "git_mode": "gitlab", "git_base_url": "http://localhost:8929/", "git_project_path": "jarvis/pay-core",
        "git_token": "glpat-secret"}).json()
    assert cfg["has_token"] and "glpat-secret" not in str(cfg)
    assert cfg["remote_url"] == "http://localhost:8929/jarvis/pay-core.git"
    # the sandbox got its credential when it was provisioned: the token is never in an agent command's environment
    env = git_env({"git_mode": "gitlab", "git_token": "glpat-secret"}, "Dev Agent")
    assert env["GIT_AUTHOR_NAME"] == "Dev Agent" and "glpat-secret" not in str(env)


def test_arrival_status_only_moves_forward(client, monkeypatch):
    pid, members, _ = _seed(client)

    async def tester_closes(ctx, issue, tool):
        await tool("jira_transition", {"key": issue.key, "status": "Done"})
        await tool("handoff", {"role": "PM", "summary": "verified, closed"})

    seen = _script(monkeypatch, {"TESTER": tester_closes})
    chat = client.post(f"/api/projects/{pid}/threads/PAY-412/chat",
                       json={"sender_member_id": members["DEV"]["id"], "message": "@tester verify"}).json()
    assert [x["role"] for x in seen] == ["TESTER", "PM"]
    # TESTER's own "Done" stands, and handing to PM (mapped to Backlog) does not reopen the ticket
    assert chat["issue"]["status"] == "Done"

    client.post(f"/api/projects/{pid}/issues/PAY-415/transition", json={"status": "In Review"})
    client.post(f"/api/projects/{pid}/threads/PAY-415/chat",
                json={"sender_member_id": members["DEV"]["id"], "message": "@pm status?"})
    assert client.get(f"/api/projects/{pid}/issues/PAY-415").json()["status"] == "In Review"  # not back to Backlog
    client.post(f"/api/projects/{pid}/threads/PAY-415/chat",
                json={"sender_member_id": members["REVIEWER"]["id"], "message": "@dev fix the review comments"})
    assert client.get(f"/api/projects/{pid}/issues/PAY-415").json()["status"] == "In Progress"  # rework loop


# ---------------------------------------------------------------- MCP: Jenkins preset, credentials, allowlist, client

def test_jenkins_mcp_preset_is_read_only_and_its_credentials_stay_on_the_server(client):
    import base64
    from app.db import JENKINS_READ_TOOLS

    pid, members, _ = _seed(client)
    jenkins = next(m for m in client.get(f"/api/mcps?member_id={members['DEVOPS']['id']}").json() if m["name"] == "Jenkins MCP")
    assert not jenkins["enabled"] and jenkins["url"].endswith("/mcp-server/mcp")
    assert set(jenkins["allowed_tools"]) == set(JENKINS_READ_TOOLS)
    assert not {"triggerBuild", "createPipeline", "replayBuild", "getSystemLog"} & set(jenkins["allowed_tools"])

    out = client.patch(f"/api/mcps/{jenkins['id']}", json={
        "enabled": True, "auth": {"type": "basic", "username": "jarvis-agent", "token": "11aa-secret"}}).json()
    assert out["enabled"] and out["headers"] == {"Authorization": "••••••••"} and "secret" not in str(out)
    # the browser sends the masked value back: the stored header is kept
    client.patch(f"/api/mcps/{jenkins['id']}", json={"headers": out["headers"]})
    from app.db import get_conn
    import json as _json
    with get_conn() as conn:
        stored = _json.loads(conn.execute("SELECT headers_json FROM mcp_servers WHERE id = ?", (jenkins["id"],)).fetchone()[0])
    assert stored["Authorization"] == "Basic " + base64.b64encode(b"jarvis-agent:11aa-secret").decode()


def test_query_param_auth_stays_on_the_server(client):
    """Penpot MCP takes its key as ?userToken=: stored like a header, masked in the API, added to the URL per call."""
    from app.services.mcp_client import split_secrets

    pid, members, _ = _seed(client)
    penpot = next(m for m in client.get(f"/api/mcps?member_id={members['BA']['id']}").json() if m["name"] == "Penpot MCP")
    assert penpot["url"].endswith(":4401/mcp")
    out = client.patch(f"/api/mcps/{penpot['id']}", json={
        "auth": {"type": "query", "param": "userToken", "token": "k+y/1"}}).json()
    assert out["headers"] == {"?userToken": "••••••••"} and "k+y" not in str(out)
    from app.db import get_conn
    import json as _json
    with get_conn() as conn:
        stored = _json.loads(conn.execute("SELECT headers_json FROM mcp_servers WHERE id = ?", (penpot["id"],)).fetchone()[0])
    url, headers = split_secrets(penpot["url"] + "?a=1", stored)
    assert url.endswith("/mcp?a=1&userToken=k%2By%2F1") and headers == {}
    out = client.patch(f"/api/mcps/{penpot['id']}", json={"auth": {"type": "none"}}).json()
    assert out["headers"] == {}


_OVERLAY = """apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
namespace: pay-{env}
resources: [../../base]
replicas:
  - name: refunds
    count: {count}
patches:
  - target: {{kind: Service, name: refunds}}
    patch: |-
      - op: replace
        path: /spec/ports/0/nodePort
        value: {port}
# Jenkins changes the two lines below (CI bumps dev; the promote job copies dev -> staging -> production).
images:
  - name: pay-refunds
    newName: 192.168.77.250:5000/pay-refunds
    newTag: "abc1234"
configMapGenerator:
  - name: app-config
    literals:
      - APP_ENV={env}
      - APP_VERSION=abc1234
"""


def _gitops_project(client, tmp_path):
    """The demo project with a deploy pipeline on a throwaway GitOps repository (dev, staging, production at abc1234)."""
    import subprocess
    from app.db import _move_envs_to_table, get_conn

    pid, members, _ = _seed(client)
    repo, work = tmp_path / "deploy.git", tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(repo)], check=True)
    (work / "base").mkdir(parents=True)
    (work / "base/kustomization.yaml").write_text(
        "apiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\nresources: [deployment.yaml, service.yaml]\n")
    for env, port, count in (("dev", 30081, 1), ("staging", 30082, 1), ("production", 30083, 2)):
        (work / "overlays" / env).mkdir(parents=True)
        (work / "overlays" / env / "kustomization.yaml").write_text(_OVERLAY.format(env=env, port=port, count=count))
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=work, check=True)
    subprocess.run(["git", "add", "-A"], cwd=work, check=True)
    subprocess.run([*git, "commit", "-qm", "seed"], cwd=work, check=True)
    subprocess.run(["git", "push", "-q", str(repo), "main"], cwd=work, check=True)
    cfg = {"jenkins_url": "http://jenkins", "ci_job": "ci", "promote_job": "promote", "argocd_url": "",
           "gitops_repo": str(repo), "namespace_prefix": "pay-", "env_url_template": "http://node:{node_port}",
           "node_ports": [30081, 30099], "image": "pay-refunds", "image_registry": "192.168.77.250:5000",
           "app_name": "refunds",
           "envs": [{"name": n, "url": f"http://node:{p}"} for n, p in
                    (("dev", 30081), ("staging", 30082), ("production", 30083))]}
    with get_conn() as conn:
        conn.execute("UPDATE projects SET deploy_json = ? WHERE id = ?", (json.dumps(cfg), pid))
        _move_envs_to_table(conn)
        if "TECH_LEAD" not in members:
            conn.execute("INSERT INTO members (id, project_id, name, email, role) "
                         "VALUES ('mem_tl', ?, 'Hai Dang', 'hai@x', 'TECH_LEAD')", (pid,))
    members = {m["role"]: m for m in client.get(f"/api/projects/{pid}/members").json()}
    return pid, members, repo


def _overlay(repo, env):
    import subprocess
    return subprocess.run(["git", "--git-dir", str(repo), "show", f"main:overlays/{env}/kustomization.yaml"],
                          capture_output=True, text=True).stdout


def test_environments_are_added_and_removed_without_code(client, tmp_path):
    pid, members, repo = _gitops_project(client, tmp_path)
    url = f"/api/projects/{pid}/deploy/environments"
    from app.services.environments import list_envs
    envs = {e["name"]: e for e in list_envs(pid)}
    assert envs["dev"]["auto_deploy"] and envs["dev"]["qa"] and envs["staging"]["promote_from"] == "dev"
    assert envs["production"]["protected"] and envs["production"]["approver_roles"] == ["TECH_LEAD", "PO"]

    devops, ba = members["DEVOPS"]["id"], members["BA"]["id"]
    assert client.post(url, json={"member_id": ba, "name": "uat", "promote_from": "dev"}).status_code == 403
    assert "lowercase" in client.post(url, json={"member_id": devops, "name": "UAT 1", "promote_from": "dev"}).text
    assert "no environment" in client.post(url, json={"member_id": devops, "name": "uat", "promote_from": "qa"}).text

    out = client.post(url, json={"member_id": devops, "name": "uat", "promote_from": "dev", "replicas": 2}).json()
    assert out["environment"]["url"] == "http://node:30084" and out["version"] == "abc1234"
    yaml = _overlay(repo, "uat")
    assert "namespace: pay-uat" in yaml and "value: 30084" in yaml and 'newTag: "abc1234"' in yaml and "count: 2" in yaml

    # staging now releases from uat; uat cannot go while staging depends on it, nor may releases loop
    assert client.patch(f"{url}/staging", json={"member_id": devops, "promote_from": "uat"}).status_code == 200
    assert [e["name"] for e in list_envs(pid)] == ["dev", "uat", "staging", "production"]
    assert "circle" in client.patch(f"{url}/uat", json={"member_id": devops, "promote_from": "staging"}).text
    assert "staging release from uat" in client.delete(f"{url}/uat?member_id={devops}").text
    assert client.patch(f"{url}/dev", json={"member_id": devops, "auto_deploy": False,
                                            "promote_from": "uat"}).status_code == 400  # nothing would get a build
    # protected: only its approvers change or remove it
    assert client.patch(f"{url}/production", json={"member_id": devops, "protected": False}).status_code == 403
    assert "protected" in client.delete(f"{url}/production?member_id={devops}").text

    client.patch(f"{url}/staging", json={"member_id": devops, "promote_from": "dev"})
    assert client.delete(f"{url}/uat?member_id={devops}").status_code == 200
    assert _overlay(repo, "uat") == "" and "uat" not in {e["name"] for e in list_envs(pid)}


def test_releases_follow_the_environment_rules(client, tmp_path, monkeypatch):
    import httpx
    from app.db import get_conn
    from app.services import deploy, environments
    from app.services.agent_runner import TurnContext, _execute_tool, _openai_tool_specs

    pid, members, repo = _gitops_project(client, tmp_path)
    # dev moves ahead: def5678 waits for staging
    environments._commit_overlays({"gitops_repo": str(repo)}, {"dev": _overlay(repo, "dev").replace("abc1234", "def5678")},
                                  "ci", "jenkins")
    calls = []

    def handler(request):
        calls.append(dict(request.url.params))
        return httpx.Response(201)

    real = httpx.AsyncClient
    monkeypatch.setattr(deploy.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(deploy, "jenkins_auth", lambda _pid: "Basic x")
    with get_conn() as conn:
        project = dict(conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone())
    cfg = deploy.deploy_config(project)

    tools = {t["function"]["name"]: t for t in _openai_tool_specs([], role="DEVOPS", deploy=cfg)}
    assert tools["release"]["function"]["parameters"]["properties"]["environment"]["enum"] == ["staging", "production"]
    assert "release" not in {t["function"]["name"] for t in _openai_tool_specs([], role="DEV", deploy=cfg)}

    ctx = TurnContext(jira=None, jira_key="PAY", server=None, role="DEVOPS", deploy=cfg)
    ok, _, why = asyncio.run(_execute_tool("release", {"environment": "dev"}, ctx))
    assert not ok and "deployed by CI" in why
    ok, title, _ = asyncio.run(_execute_tool("release", {"environment": "staging"}, ctx))
    assert ok and calls == [{"FROM": "dev", "TO": "staging", "TAG": "def5678"}]
    ok, _, why = asyncio.run(_execute_tool("release", {"environment": "production"}, ctx))
    assert not ok and "One release per turn" in why

    # production is protected: nothing happens without a Tech Lead's or PO's approval of that exact version
    ctx = TurnContext(jira=None, jira_key="PAY", server=None, role="DEVOPS", deploy=cfg)
    environments._commit_overlays({"gitops_repo": str(repo)},
                                  {"staging": _overlay(repo, "staging").replace("abc1234", "def5678")}, "rel", "jenkins")
    ok, title, why = asyncio.run(_execute_tool("release", {"environment": "production"}, ctx))
    assert not ok and "approval" in title and "TECH_LEAD or PO" in why and len(calls) == 1
    approve = f"/api/projects/{pid}/deploy/environments/production/approve"
    assert "Only TECH_LEAD or PO" in client.post(approve, json={"member_id": members["DEVOPS"]["id"]}).text
    out = client.post(approve, json={"member_id": members["TECH_LEAD"]["id"]}).json()
    assert out["version"] == "def5678" and out["member_name"] == members["TECH_LEAD"]["name"]
    ok, title, _ = asyncio.run(_execute_tool("release", {"environment": "production"}, ctx))
    assert ok and "approved by" in title and calls[-1] == {"FROM": "staging", "TO": "production", "TAG": "def5678"}
    assert environments.active_approval(pid, "production") is None  # used once

    ctx = TurnContext(jira=None, jira_key="PAY", server=None, role="DEV", deploy=cfg)
    ok, _, why = asyncio.run(_execute_tool("release", {"environment": "staging"}, ctx))
    assert not ok and "Only the DEVOPS" in why


def test_triggerbuild_is_never_used_for_releases(monkeypatch):
    from app.services import agent_runner
    from app.services.agent_runner import TurnContext, _execute_tool

    calls = []

    async def fake_call(mcp, tool, args, **_kw):
        calls.append((tool, args))
        return True, "queued", []

    monkeypatch.setattr(agent_runner, "call_mcp_tool_full", fake_call)
    jenkins = {"name": "Jenkins MCP", "url": "http://j/mcp-server/mcp", "headers": {},
               "discovered_tools": ["triggerBuild", "getBuild"], "allowed_tools": ["triggerBuild", "getBuild"],
               "tool_schemas": [{"name": "triggerBuild"}, {"name": "getBuild"}]}
    ctx = TurnContext(jira=None, jira_key="PAY", server=None, role="DEVOPS", enabled_mcps=[jenkins], deploy={})
    ok, summary, why = asyncio.run(_execute_tool("jenkins__triggerBuild", {"jobFullName": "promote"}, ctx))
    assert not ok and "refused" in summary and "release" in why and not calls


def test_tool_markup_written_as_text_is_dropped():
    from app.services.agent_runner import strip_tool_markup

    raw = "Fixed _round2.\n\n<｜DSML｜tool_calls> <｜DSML｜invoke name=\"bash\"> x </｜DSML｜invoke>"
    assert strip_tool_markup(raw) == "Fixed _round2."
    assert strip_tool_markup("<｜DSML｜tool_calls><｜DSML｜invoke>") == ""
    assert strip_tool_markup("plain answer | with pipes") == "plain answer | with pipes"


def test_handoff_to_review_needs_green_ci():
    """DEV cannot hand a ticket to REVIEWER while its MR's CI is red, whatever the agent claims."""
    from types import SimpleNamespace
    from app.services.agent_runner import TurnContext, _execute_tool

    state = {"pipeline": "failed"}

    class Code:
        async def list_mrs(self, st="opened"):
            return [SimpleNamespace(iid=3, issue_key="PAY-423", pipeline=state["pipeline"]),
                    SimpleNamespace(iid=4, issue_key="PAY-999", pipeline="failed")]

    ctx = TurnContext(jira=None, jira_key="PAY", server=None, role="DEV", code=Code(), issue_key="PAY-423")
    ok, summary, out = asyncio.run(_execute_tool("handoff", {"role": "REVIEWER", "summary": "done"}, ctx))
    assert not ok and "CI failed" in summary and "!3" in out and ctx.handoff is None
    state["pipeline"] = "success"
    ok, _, _ = asyncio.run(_execute_tool("handoff", {"role": "REVIEWER", "summary": "done"}, ctx))
    assert ok and ctx.handoff["role"] == "REVIEWER"


def test_mcp_allowlist_blocks_write_tools():
    from app.services.agent_runner import TurnContext, _execute_tool

    mcp = {"name": "Jenkins MCP", "url": "", "headers": {}, "discovered_tools": ["getBuildLog", "triggerBuild"],
           "allowed_tools": ["getBuildLog"]}
    ctx = TurnContext(jira=None, jira_key="PAY", server=None, role="DEVOPS", enabled_mcps=[mcp])
    ok, summary, out = asyncio.run(_execute_tool("call_mcp_tool", {"mcp_name": "jenkins", "tool_name": "triggerBuild"}, ctx))
    assert not ok and "not allowed" in summary and "getBuildLog" in out
    ok, _, _ = asyncio.run(_execute_tool("call_mcp_tool", {"mcp_name": "jenkins", "tool_name": "getBuildLog"}, ctx))
    assert ok


def test_mcp_client_handles_sessions_and_event_streams(monkeypatch):
    import json as _json
    import httpx
    from app.services import mcp_client

    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            return httpx.Response(200)
        body = _json.loads(request.content)
        seen.append((body.get("method"), request.headers.get("mcp-session-id"), request.headers.get("authorization")))
        if body.get("method") == "initialize":
            return httpx.Response(200, headers={"mcp-session-id": "s1"},
                                  json={"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": "2025-06-18"}})
        if "id" not in body:
            return httpx.Response(202)
        if body["method"] == "tools/list":
            result = {"tools": [{"name": "getJobs"}, {"name": "getBuildLog"}]}
        else:
            result = {"content": [{"type": "text", "text": "Started by GitLab push\nFinished: SUCCESS"}]}
        sse = f"event: message\ndata: {_json.dumps({'jsonrpc': '2.0', 'id': body['id'], 'result': result})}\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=sse)

    real = httpx.AsyncClient
    monkeypatch.setattr(mcp_client.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    ok, tools, _ = asyncio.run(mcp_client.discover_mcp_tools("http://j/mcp-server/mcp", {"Authorization": "Basic x"}))
    assert ok and [t["name"] for t in tools] == ["getJobs", "getBuildLog"] and tools[0]["inputSchema"]["type"] == "object"
    assert seen[0] == ("initialize", None, "Basic x") and seen[-1] == ("tools/list", "s1", "Basic x")
    ok, text = asyncio.run(mcp_client.call_mcp_tool({"name": "Jenkins MCP", "url": "http://j/mcp-server/mcp"},
                                                    "getBuildLog", {"jobFullName": "x"}))
    assert ok and "Finished: SUCCESS" in text

    # Inside one agent turn, calls to the same server share a session (Playwright keeps its page per session),
    # and the session is closed when the turn ends.
    seen.clear()
    deletes = []
    inner = handler

    def counting(request):
        if request.method == "DELETE":
            deletes.append(request.headers.get("mcp-session-id"))
        return inner(request)

    monkeypatch.setattr(mcp_client.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(counting), **kw))
    server = {"name": "Playwright MCP", "url": "http://p/mcp"}

    async def turn():
        async with mcp_client.mcp_session_scope():
            await mcp_client.call_mcp_tool_full(server, "browser_navigate", {"url": "http://x"})
            await mcp_client.call_mcp_tool_full(server, "browser_take_screenshot", {})
            assert deletes == []

    asyncio.run(turn())
    assert [m for m, _, _ in seen].count("initialize") == 1
    assert [m for m, _, _ in seen if m == "tools/call"] == ["tools/call", "tools/call"]
    assert deletes == ["s1"]



def test_agents_work_jira_through_the_mock_jira_mcp(client, monkeypatch):
    """The agent's Jira MCP preset points at the mock Jira MCP server (its own app); calls go over real HTTP."""
    import httpx
    from app.jira_mcp_server import app
    from app.services import mcp_client

    real = httpx.AsyncClient
    monkeypatch.setattr(mcp_client.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.ASGITransport(app=app), **kw))
    pid, members, _ = _seed(client)
    created = {}

    async def ba(ctx, issue, tool):
        ok, label, out = await tool("jira__createJiraIssue", {"projectKey": "PAY", "issueType": "Story",
                                                             "summary": "Refund status page", "priority": "High",
                                                             "description": "## AC\n- shows status"})
        assert ok, out
        created["key"] = json.loads(out)["key"]
        ok, _, out = await tool("jira__addOrEditJiraIssueComment", {"issueIdOrKey": issue.key, "commentBody": "Split out " + created["key"]})
        assert ok, out
        ok, _, out = await tool("jira__listJiraIssueTransitions", {"issueIdOrKey": created["key"]})
        to_spec = next(t["id"] for t in json.loads(out)["transitions"] if t["name"] == "Spec")
        ok, _, out = await tool("jira__transitionJiraIssue", {"issueIdOrKey": created["key"], "transition": {"id": to_spec}})
        assert ok and json.loads(out)["status"] == "Spec"
        ok, _, out = await tool("jira__createJiraIssue", {"projectKey": "OTHER", "issueType": "Task", "summary": "x"})
        assert not ok and "not found" in out  # the mock site only has the linked project
        ok, _, out = await tool("jira__searchJiraIssuesUsingJql", {"jql": 'text ~ "Refund status"'})
        assert json.loads(out)["total"] == 1
        return "done"

    _script(monkeypatch, {"BA": ba})
    client.post(f"/api/projects/{pid}/threads/PAY-415/chat",
                json={"sender_member_id": members["BA"]["id"], "message": "split the export page into its own story"})
    issue = client.get(f"/api/projects/{pid}/issues/{created['key']}").json()
    assert issue["summary"] == "Refund status page" and issue["status"] == "Spec" and issue["priority"] == "High"
    comments = client.get(f"/api/projects/{pid}/issues/PAY-415").json()["comments"]
    assert comments[-1]["author"] == "BA Spec & Design Agent" and created["key"] in comments[-1]["body"]


def test_spec_mcps_are_adapted_for_a_repository_workspace(tmp_path, monkeypatch):
    from app.services import spec_tools

    def _finish(*a):
        return asyncio.run(spec_tools.finish(*a))
    from app.services.agent_runner import _openai_tool_specs

    create = {"name": "create_diagram", "inputSchema": {"type": "object", "properties": {"mermaid": {"type": "string"}}}}
    render = {"name": "generate_mermaid_diagram",
              "inputSchema": {"type": "object", "properties": {"mermaid": {"type": "string"},
                                                               "outputType": {"enum": ["png", "svg", "mermaid"]}}}}
    assert "save_as" in spec_tools.adapt_schema("draw_io", create)["properties"]
    assert "outputType" not in spec_tools.adapt_schema("mermaid", render)["properties"]
    # a Mermaid render is always a PNG that comes back to the agent, never a link to a public renderer
    assert spec_tools.prepare("mermaid", "generate_mermaid_diagram", {"mermaid": "a", "outputType": "svg"}) == (
        {"mermaid": "a", "outputType": "png"}, "")
    assert spec_tools.prepare("draw_io", "create_diagram", {"mermaid": "a", "save_as": " d/x.drawio "}) == (
        {"mermaid": "a"}, "d/x.drawio")

    mcps = [{"name": "draw.io MCP", "allowed_tools": spec_tools.DRAWIO_TOOLS, "discovered_tools": [],
             "tool_schemas": [create]}]
    specs = {t["function"]["name"]: t["function"] for t in _openai_tool_specs(mcps, "PAY", "ticket", "BA", True)}
    assert "save_as" in specs["draw_io__create_diagram"]["parameters"]["properties"]
    assert {"bash", "mr_create", "mr_list"} <= set(specs)  # the BA writes the spec on a branch and opens the MR

    fake_sandboxes(monkeypatch, tmp_path)
    server = {"id": "ws", "exec_mode": "sandbox", "work_dir": "/workspace/repo"}
    ws = tmp_path / "ws"
    model = '<mxGraphModel><root><mxCell id="2" vertex="1"/><mxCell id="3" edge="1"/></root></mxGraphModel>'
    out = (json.dumps({"xml": model}) + "\nOpen it at https://app.diagrams.net/#create=abc\n"
           "The user sees the diagram inline.\nUse search_shapes for icons.")

    ok, msg = _finish("draw_io", "create_diagram", True, out, "docs/spec/diagrams/flow.drawio", server)
    saved = ws / "docs/spec/diagrams/flow.drawio"
    assert ok and saved.exists() and "1 shapes, 1 connectors" in msg
    assert "app.diagrams.net" not in msg and "<mxGraphModel" not in msg  # no XML or public link back to the model
    text = saved.read_text()
    assert text.startswith('<mxfile host="jarvis-platform">') and 'name="flow"' in text and model in text

    # an agent that sends a whole <mxfile> (draw.io XML in, returned as it is) gets it saved once, not wrapped twice
    whole = '<mxfile host="x"><diagram id="a" name="p">' + model + "</diagram></mxfile>"
    ok, _ = _finish("draw_io", "create_diagram", True, json.dumps({"xml": whole}), "f2.drawio", server)
    assert ok and (ws / "f2.drawio").read_text().count("<mxfile") == 1

    for bad in ("../outside.drawio", "/tmp/x.drawio", "docs/spec/flow.png"):
        ok, msg = _finish("draw_io", "create_diagram", True, out, bad, server)
        assert not ok, bad
    assert not (tmp_path / "outside.drawio").exists()
    ok, msg = _finish("draw_io", "create_diagram", True, out, "x.drawio", {"exec_mode": "ssh", "work_dir": "/"})
    assert not ok and "needs a workspace" in msg
    ok, msg = _finish("draw_io", "create_diagram", True, out, "", server)
    assert "NOT saved" in msg
    # other tools and failures pass through untouched
    assert _finish("draw_io", "search_shapes", True, out, "", server) == (True, out)
    assert _finish("draw_io", "create_diagram", False, "boom", "x.drawio", server) == (False, "boom")








def test_sandbox_commands_run_under_timeout_and_bash_in_the_workspace(monkeypatch):
    import shlex

    from app.services import sandbox

    sent = []

    async def prepared(server):
        return "ws-srv-u-nam"

    async def execute(name, argv, timeout):
        sent.append((name, argv, timeout))
        return {"stdout": "ok\n", "stderr": "", "exit_code": 0}

    monkeypatch.setattr(sandbox, "_prepared", prepared)
    monkeypatch.setattr(sandbox, "_execute", execute)
    server = {"id": "srv_u_nam", "name": "n", "project_id": "p", "exec_mode": "sandbox", "work_dir": "/workspace/repo"}
    code, out, _ = asyncio.run(sandbox.run(server, "git status && ls | wc -l", 30, {"GIT_AUTHOR_NAME": "Dev Agent",
                                                                                   "BAD-KEY": "x"}))
    assert (code, out) == (0, "ok\n")
    name, argv, timeout = sent[0]
    parts = shlex.split(argv)  # what the upstream runtime does with the command: no shell of its own
    assert parts[:2] == ["bash", "-c"] and len(parts) == 3
    outer = parts[2]
    assert '>"$o" 2>"$e" </dev/null' in outer and outer.endswith("exit $rc")  # background jobs cannot hold the pipe
    inner = shlex.split(outer.split("; ", 1)[1].split(' >"$o"')[0])
    assert inner[:6] == ["timeout", "-k", "5", "30", "bash", "-c"] and len(inner) == 7
    assert "export GIT_AUTHOR_NAME='Dev Agent';" in inner[6] and "BAD-KEY" not in inner[6]
    assert "cd /workspace/repo && { git status && ls | wc -l" in inner[6]
    assert sandbox.sandbox_name({"id": "srv_U_nam"}) == "ws-srv-u-nam"
    m = sandbox.manifest("ws-x", {"id": "srv_u_nam", "project_id": "p"})
    pod = m["spec"]["podTemplate"]["spec"]
    assert "runtimeClassName" not in pod and m["spec"]["service"] is True  # the default runtime (runc)
    assert pod["automountServiceAccountToken"] is False and pod["securityContext"]["runAsNonRoot"] is True
    box = pod["containers"][0]["securityContext"]
    assert box == {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}
    assert m["spec"]["volumeClaimTemplates"][0]["metadata"]["name"] == "workspace"


def test_a_sandbox_server_is_a_personal_workspace_named_after_its_id(client, monkeypatch):
    from app.services import sandbox

    base = {"project_id": "proj_pay_core", "name": "my vm", "exec_mode": "ssh", "host": "ignored"}
    assert client.post("/api/servers", json=base).status_code == 422  # no owner
    assert client.post("/api/servers", json={**base, "owner_member_id": "mem_nobody"}).status_code == 400
    r = client.post("/api/servers", json={**base, "scope": "project_env", "owner_member_id": "mem_dev"})
    assert r.status_code == 200, r.text
    srv = r.json()  # whatever was asked for, a server is a member's sandbox
    assert (srv["exec_mode"], srv["scope"]) == ("sandbox", "personal")
    assert srv["host"] == sandbox.sandbox_name(srv) and srv["work_dir"] == "/workspace/repo"

    calls = []

    async def state(server):
        return "running"

    async def suspend(server):
        calls.append(server["id"])

    monkeypatch.setattr(sandbox, "state", state)
    monkeypatch.setattr(sandbox, "suspend", suspend)
    r = client.delete(f"/api/servers/{srv['id']}")
    assert r.status_code == 200 and calls == [srv["id"]] and "volume is kept" in r.json()["note"]


def test_previews_need_a_members_ticket_and_never_expose_the_runtime_port(client, monkeypatch):
    from starlette.testclient import TestClient

    import app.preview as proxy
    from app.services import preview

    srv = client.post("/api/servers", json={"project_id": "proj_pay_core", "name": "fe",
                                            "owner_member_id": "mem_dev"}).json()
    ask = lambda port, who="mem_reviewer": client.post(f"/api/servers/{srv['id']}/preview",
                                                       json={"sender_member_id": who, "port": port})
    assert ask(8888).status_code == 400 and ask(5173, "mem_nobody").status_code == 400
    r = ask(5173)
    assert r.status_code == 200
    url, origin = r.json()["url"], r.json()["origin"]
    assert origin == f"http://5173--{preview.label(srv)}.localhost:8102" and url.startswith(origin + "/?")
    assert preview.resolve_host(origin.split("//")[1])[0]["id"] == srv["id"]
    assert preview.resolve_host("5173--nope.localhost:8102") is None

    ticket = url.split(preview.TICKET_PARAM + "=")[1]
    assert preview.verify(ticket, "t", srv["id"], 5173) == "mem_reviewer"
    assert preview.verify(ticket, "t", srv["id"], 3000) is None  # another port
    assert preview.verify(ticket, "s", srv["id"], 5173) is None  # a ticket is not a session
    assert preview.verify(ticket[:-2] + "xx", "t", srv["id"], 5173) is None

    seen = []

    async def pod_ip(server, fresh=False):
        return "10.0.0.9"

    async def send(request, stream=False):
        seen.append(request)
        import httpx

        # what the router really sends: a body it already decoded, with the upstream's Content-Encoding left on
        return httpx.Response(200, headers={"content-type": "text/plain", "content-encoding": "gzip"},
                              stream=httpx.ByteStream(b"hello from the sandbox"), request=request)

    monkeypatch.setattr(proxy, "pod_ip", pod_ip)
    monkeypatch.setattr(proxy.sandbox, "_router_token", lambda: "router-secret")
    monkeypatch.setattr(proxy._http(), "send", send)
    web = TestClient(proxy.app, base_url=origin)
    assert web.get("/").status_code == 401  # no session
    assert web.get("/?" + preview.TICKET_PARAM + "=bogus").status_code == 401
    r = web.get(f"/?a=1&{preview.TICKET_PARAM}={ticket}", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/?a=1" and preview.COOKIE in r.cookies
    r = web.post("/api/x?q=1", content=b'{"a":1}', headers={"Origin": origin, "Authorization": "Bearer app"})
    assert r.status_code == 200, r.text[:300]
    assert r.text == "hello from the sandbox" and "content-encoding" not in r.headers
    up = seen[-1]
    assert str(up.url) == "http://192.168.67.2:30880/api/x?q=1"
    assert up.headers["authorization"] == "Bearer router-secret" and up.headers["x-sandbox-pod-ip"] == "10.0.0.9"
    assert up.headers["x-sandbox-port"] == "5173" and up.headers["content-length"] == "7"
    assert up.headers["origin"] == "http://10.0.0.9:5173" and preview.COOKIE not in up.headers.get("cookie", "")
    assert web.post("/api/x", content=b"{}", headers={"Origin": "http://evil.example"}).status_code == 403
    assert TestClient(proxy.app, base_url=f"http://8888--{preview.label(srv)}.localhost:8102").get("/").status_code == 403


def test_the_mock_jira_mcp_runs_apart_from_the_backend(client):
    """A backend restart must not cut agents off from Jira: the mock Jira MCP is its own app, and agents' presets
    made when it lived in the backend are moved to it."""
    from fastapi.testclient import TestClient

    from app.config import settings
    from app.db import _point_jira_mcps, get_conn
    from app.jira_mcp_server import app as jira_app

    pid, members, _ = _seed(client)
    assert client.post(f"/mcp/jira/{pid}", json={}).status_code == 404  # no longer in the backend
    with TestClient(jira_app) as jc:
        assert jc.get("/health").json() == {"status": "ok"}
    dev = members["DEV"]["id"]
    with get_conn() as conn:
        conn.execute("UPDATE mcp_servers SET url = ? WHERE member_id = ? AND name = 'Jira MCP'",
                     (f"http://127.0.0.1:8000/mcp/jira/{pid}", dev))
        _point_jira_mcps(conn)
        url = conn.execute("SELECT url FROM mcp_servers WHERE member_id = ? AND name = 'Jira MCP'", (dev,)).fetchone()[0]
    assert url == f"{settings.jira_mcp_url}/mcp/jira/{pid}"


def test_no_spec_approval_gate(client):
    """Spec and code merge together; the person who merges reads both. No Tech Lead approval of docs/spec."""
    from app.services.agent_runner import spec_flow

    pid = client.get("/api/projects").json()[0]["id"]
    assert client.post(f"/api/projects/{pid}/code/mrs/1/spec-approve", json={"sender_member_id": "x"}).status_code in (404, 405)

    class Ctx:
        enabled_mcps: list = []
        code = None

    for role in ("BA", "DEV", "REVIEWER", "TESTER"):
        assert "Tech Lead" not in spec_flow(role, "PAY-1-x", Ctx())


# ---------------------------------------------------------------- the ticket orchestrator

def _orch_wait(client, pid, key, until=("waiting", "done", "blocked", "stopped"), timeout=10.0):
    import time

    end = time.time() + timeout
    while time.time() < end:
        o = client.get(f"/api/projects/{pid}/threads/{key}/orchestrator").json()
        if o.get("state") in until:
            return o
        time.sleep(0.05)
    raise AssertionError(f"orchestrator still {o}")


def test_orchestrator_delegates_waits_and_is_woken_by_a_person(client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "llm_api_key", "test")
    pid, members, _ = _seed(client)
    turns = []

    async def orchestrator(ctx, issue, tool):
        turns.append(ctx.mode)
        if len(turns) == 1:
            ok, title, report = await tool("delegate", {"role": "DEV", "objective": "implement it", "output": "MR",
                                                        "boundaries": "this ticket only"})
            assert ok and "suggests handing the ticket to REVIEWER" in report
            ok, *_ = await tool("wait_for", {"event": "human", "question": "Which currency?"})
            assert ok
            return "DEV implemented it; waiting for an answer."
        await tool("finish", {"outcome": "done", "summary": "verified"})
        return "Done."

    async def dev(ctx, issue, tool):
        await tool("handoff", {"role": "REVIEWER", "summary": "MR !5 open"})

    seen = _script(monkeypatch, {"ORCHESTRATOR": orchestrator, "DEV": dev})
    start = client.post(f"/api/projects/{pid}/threads/PAY-418/orchestrator",
                        json={"sender_member_id": members["DEV"]["id"]})
    assert start.status_code == 200, start.text
    o = _orch_wait(client, pid, "PAY-418")
    assert o["state"] == "waiting" and o["waiting"] == {"event": "human", "question": "Which currency?"}
    assert o["turns"] == 1 and o["delegations"] == 1 and o["started_by"] == members["DEV"]["name"]
    assert [x["role"] for x in seen] == ["ORCHESTRATOR", "DEV"] and seen[0]["mode"] == "conductor"
    assert seen[1]["message"].startswith("Task from Orchestrator (coordinator)")
    thread = next(t for t in client.get(f"/api/projects/{pid}/threads").json() if t["thread_key"] == "PAY-418")
    assert thread["pending_handoff"] is None and thread["orchestration"] == "waiting"  # the orchestrator decides

    # a person's untagged message is the answer: it wakes the orchestrator, which finishes
    chat = client.post(f"/api/projects/{pid}/threads/PAY-418/chat",
                       json={"sender_member_id": members["DEV"]["id"], "message": "EUR"}).json()
    assert [m["sender_type"] for m in chat["messages"]] == ["human"]
    o = _orch_wait(client, pid, "PAY-418", until=("done",))
    assert o["summary"] == "verified" and o["turns"] == 2
    assert seen[-1]["role"] == "ORCHESTRATOR" and "EUR" in seen[-1]["message"]


def test_orchestrator_guards(client, monkeypatch):
    from app.config import settings
    from app.db import get_conn
    from app.services import orchestrator

    pid, members, _ = _seed(client)
    body = {"sender_member_id": members["DEV"]["id"]}
    assert client.post(f"/api/projects/{pid}/threads/PAY-418/orchestrator", json=body).status_code == 400  # no model
    monkeypatch.setattr(settings, "llm_api_key", "test")
    assert client.post(f"/api/projects/{pid}/threads/_project/orchestrator", json=body).status_code == 400

    async def idle(ctx, issue, tool):
        await tool("wait_for", {"event": "merge", "mr_iid": 7})

    _script(monkeypatch, {"ORCHESTRATOR": idle})
    client.post(f"/api/projects/{pid}/threads/PAY-418/orchestrator", json=body)
    assert _orch_wait(client, pid, "PAY-418")["waiting"] == {"event": "merge", "mr_iid": 7}

    # while a turn runs, people wait (409); a tagged agent can be asked while it sleeps
    with get_conn() as conn:
        conn.execute("UPDATE orchestrations SET state = 'running' WHERE thread_key = 'PAY-418'")
    chat = client.post(f"/api/projects/{pid}/threads/PAY-418/chat", json={**body, "message": "hi"})
    assert chat.status_code == 409
    assert client.post(f"/api/projects/{pid}/threads/PAY-418/orchestrator", json=body).status_code == 409

    # a restart cuts the turn: the run waits for a person
    orchestrator.recover()
    o = client.get(f"/api/projects/{pid}/threads/PAY-418/orchestrator").json()
    assert o["state"] == "waiting" and o["waiting"]["event"] == "human"

    stopped = client.post(f"/api/projects/{pid}/threads/PAY-418/orchestrator/stop", json=body).json()
    assert stopped["state"] == "stopped"
    msgs = client.get(f"/api/projects/{pid}/threads/PAY-418/messages").json()
    assert "stopped the orchestrator" in msgs[-1]["content"]


def test_orchestrator_wait_for_checks_its_arguments():
    from app.services.agent_runner import TurnContext, _conductor_step

    ctx = TurnContext(jira=None, jira_key="", server=None, mode="conductor",
                      deploy={"envs": [{"name": "dev", "url": "http://x:30120"}]})
    assert not _conductor_step("wait_for", {"event": "ci"}, ctx)[0]  # needs the MR
    assert not _conductor_step("wait_for", {"event": "deploy", "environment": "prod", "version": "abc1234"}, ctx)[0]
    assert not _conductor_step("finish", {"outcome": "done"}, ctx)[0]  # needs a summary
    assert _conductor_step("wait_for", {"event": "deploy", "environment": "dev", "version": "ABC1234ff"}, ctx)[0]
    assert ctx.events[-1] == {"type": "wait", "event": "deploy", "environment": "dev", "version": "abc1234"}


def test_orchestrator_waits_for_a_merge_only_once_the_mr_is_approved():
    """Found in the QA trial: REVIEWER ran out of rounds with "APPROVED" only in its report, and the orchestrator
    waited for a merge of an MR nobody had reviewed."""
    import asyncio

    from app.services.agent_runner import TurnContext, _execute_tool
    from app.services.code_host import MergeRequest

    mr = MergeRequest(iid=1, title="QA-1", description="", source_branch="QA-1", target_branch="main",
                      state="opened", author="dev", issue_key="QA-1", url="", sha="4d2a6d9", pipeline="success")

    class Code:
        async def get_mr(self, iid):
            return mr

    def wait(agents):
        ctx = TurnContext(jira=None, jira_key="", server=None, mode="conductor", code=Code(), agents=agents)
        return asyncio.run(_execute_tool("wait_for", {"event": "merge", "mr_iid": 1}, ctx)), ctx

    (ok, title, out), ctx = wait(["BA", "DEV", "REVIEWER"])
    assert not ok and title == "MR !1 is not approved" and "mr_review" in out and not ctx.events
    mr.changes_requested = True
    assert "DEV first" in wait(["DEV", "REVIEWER"])[0][2]
    mr.changes_requested, mr.approved_by = False, ["reviewer"]
    (ok, _, _), ctx = wait(["DEV", "REVIEWER"])
    assert ok and ctx.events[-1] == {"type": "wait", "event": "merge", "mr_iid": 1}
    mr.approved_by = []
    assert wait(["DEV"])[0][0]  # no REVIEWER agent: a person reviews


def test_a_repeat_read_in_one_turn_is_not_sent_again():
    import asyncio

    from app.services.agent_runner import TurnContext, _execute_code_tool

    class Code:
        default_branch = "main"

        async def read_file(self, path, ref):
            return "print('app')\n" if path == "app.py" else "other"

        async def diff(self, iid):
            return "--- app.py\n+++ app.py\n+x"

    ctx = TurnContext(jira=None, jira_key="", server=None, role="REVIEWER", code=Code())

    def read(name, args):
        return asyncio.run(_execute_code_tool(name, args, ctx))

    assert read("repo_read_file", {"path": "app.py", "ref": "QA-1"}) == (True, "Read app.py@QA-1", "print('app')\n")
    ok, title, out = read("repo_read_file", {"path": "app.py", "ref": "4d2a6d9"})  # the branch head: same content
    assert ok and title == "Read app.py@4d2a6d9: already read"
    assert "Read app.py@QA-1" in out and "mr_review now" in out and "print" not in out
    assert read("mr_diff", {"iid": 1})[2].startswith("--- app.py")
    assert read("mr_diff", {"iid": 1})[1] == "Diff of MR !1: already read"
    assert read("repo_read_file", {"path": "README.md"})[2] == "other"


def test_a_cut_diff_says_so():
    import asyncio

    from app.services.code_host import DIFF_LIMIT, RestGitLab

    host = RestGitLab.__new__(RestGitLab)

    async def files(iid, per_page):
        return [{"old_path": "a.py", "new_path": "a.py", "diff": "+" * DIFF_LIMIT},
                {"old_path": "b.py", "new_path": "b.py", "diff": "+b"}]

    host._diff_files = files
    out = asyncio.run(host.diff(1))
    assert out.endswith("[diff cut at 14000 characters; changed files: a.py, b.py. Read the rest with repo_read_file.]")


def test_orchestrator_is_woken_when_the_environment_runs_the_version(client, monkeypatch):
    import asyncio
    import json
    import time

    from app.db import get_conn, now_iso
    from app.services import deploy, orchestrator

    pid, members, _ = _seed(client)
    with get_conn() as conn:
        conn.execute("INSERT INTO orchestrations (project_id, thread_key, state, waiting_json, started_by, started_at, "
                     "updated_at) VALUES (?, 'PAY-418', 'waiting', ?, ?, ?, ?)",
                     (pid, json.dumps({"event": "deploy", "environment": "dev", "version": "abc1234",
                                       "since": time.time()}), members["DEV"]["id"], now_iso(), now_iso()))
    env = {"name": "dev", "url": "http://dev:30120"}
    monkeypatch.setattr(deploy, "deploy_config", lambda project: {"envs": [env], "pipeline": {}})
    running = {"version": "0000000"}

    async def health(client_, e, path="/health"):
        return {"name": e["name"], "url": e["url"], "ok": True, "version": running["version"], "detail": ""}

    monkeypatch.setattr(deploy, "_health", health)
    row = orchestrator._row(pid, "PAY-418")
    assert asyncio.run(orchestrator._event(row)) is None  # still the old version
    running["version"] = "abc1234"
    assert "runs abc1234 and is healthy" in asyncio.run(orchestrator._event(row))
    row["waiting"]["since"] = time.time() - 3600
    running["version"] = "0000000"
    assert "Still nothing after 30 minutes" in asyncio.run(orchestrator._event(row))


def test_a_merge_under_the_orchestrator_queues_no_qa_handoff(client):
    import asyncio
    import json
    import time

    from app.api.workspace import _load_project, _pending, on_merged
    from app.db import get_conn, now_iso
    from app.services.code_host import MergeRequest

    pid, members, _ = _seed(client)
    project = _load_project(pid)
    mr = MergeRequest(iid=5, title="PAY-418: x", description="", source_branch="PAY-418-x", target_branch="main",
                      state="merged", author="dev", issue_key="PAY-418", url="", sha="abc1234", pipeline="success")
    with get_conn() as conn:
        conn.execute("INSERT INTO orchestrations (project_id, thread_key, state, waiting_json, started_by, started_at, "
                     "updated_at) VALUES (?, 'PAY-418', 'waiting', ?, ?, ?, ?)",
                     (pid, json.dumps({"event": "merge", "mr_iid": 5, "since": time.time()}), members["DEV"]["id"],
                      now_iso(), now_iso()))
    asyncio.run(on_merged(project, mr, "lead"))
    assert _pending(pid, "PAY-418") is None  # the orchestrator decides on QA, nobody has to approve it
    assert "lead merged MR !5" in client.get(f"/api/projects/{pid}/threads/PAY-418/messages").json()[-1]["content"]

    with get_conn() as conn:
        conn.execute("UPDATE orchestrations SET state = 'done' WHERE thread_key = 'PAY-418'")
    asyncio.run(on_merged(project, mr, "lead"))
    assert _pending(pid, "PAY-418")["role"] == "TESTER"  # without it, as before


def test_an_approval_after_a_request_for_changes_counts():
    from app.services.code_host import _last_verdict

    asked = {"body": "**Changes requested**\n\n1. tests"}
    ok = {"body": "**Approved**\n\nlooks good"}
    chat = {"body": "a comment"}
    assert _last_verdict([asked, ok, chat]) == "approve"
    assert _last_verdict([ok, asked]) == "changes"
    assert _last_verdict([chat]) == ""


# ------------------------------------------------------------------------------------------------ live view


def test_thread_live_sends_a_snapshot_then_the_runs_events(client, monkeypatch):
    from app.api import workspace
    from app.services import live

    monkeypatch.setattr(workspace, "LIVE_CONNECTION_SECONDS", 2)
    pid, _, _ = _seed(client)
    run = live.start(pid, "PAY-418", "DEV", "Dev Agent")  # a turn already going when the browser opens the thread
    run.step_start("bash", "pytest -q")
    events = []
    with client.stream("GET", f"/api/projects/{pid}/threads/pay-418/live") as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        assert "no-transform" in r.headers["cache-control"]  # or a compressing proxy holds the events back
        for line in r.iter_lines():
            if not line.startswith("data: "):
                continue
            events.append(json.loads(line[6:]))
            if events[-1]["type"] == "snapshot":  # from another thread than the server's loop, as a pool would
                run.step("bash", "pytest -q", True, "3 passed", [])
                run.text("All tests pass.")
                live.end(run)
    snap = events[0]
    assert snap["type"] == "snapshot" and [r["role"] for r in snap["runs"]] == ["DEV"]
    assert snap["runs"][0]["items"] == [{"kind": "tool", "tool": "bash", "hint": "pytest -q", "running": True}]
    assert [e["type"] for e in events[1:]] == ["step", "text", "run_end"]
    assert events[1]["output"] == "3 passed" and events[2]["delta"] == "All tests pass." and not events[3]["error"]
    assert live.snapshot(pid, "PAY-418") == []  # an ended run is not in the next snapshot


def test_an_agent_turn_is_streamed_step_by_step_then_its_message(client, monkeypatch):
    from uuid import uuid4

    from app.config import settings
    from app.services import agent_graph, agent_runner, live

    monkeypatch.setattr(settings, "llm_api_key", "test")
    events: list[tuple[str, dict]] = []
    real_publish = live.publish
    monkeypatch.setattr(live, "publish", lambda pid, key, ev: (events.append((key, ev)), real_publish(pid, key, ev)))

    async def graph(**kw):  # the model loop, scripted: one tool call, then a streamed reply
        await kw["execute"]("bash", {"command": "pytest -q"})
        tokens = kw["callbacks"][0]
        rid = uuid4()
        await tokens.on_chat_model_start({}, [], run_id=rid, metadata={"langgraph_node": "model"})
        for t in ("Tests ", "pass."):
            await tokens.on_llm_new_token(t, run_id=rid)
        summary_call = uuid4()  # the summarization middleware's model call is not the agent talking
        await tokens.on_chat_model_start({}, [], run_id=summary_call, metadata={"langgraph_node": "Summarization"})
        await tokens.on_llm_new_token("summary of the past", run_id=summary_call)
        return agent_graph.GraphTurn(text="Tests pass.", limit_hit=False, model_calls=2)

    monkeypatch.setattr(agent_runner, "run_graph_turn", graph)
    pid, members, _ = _seed(client)
    chat = client.post(f"/api/projects/{pid}/threads/PAY-418/chat",
                       json={"sender_member_id": members["DEV"]["id"], "message": "@dev run the tests"})
    assert chat.status_code == 200, chat.text
    assert {k for k, _ in events} == {"PAY-418"}
    kinds = [e["type"] for _, e in events]
    assert kinds == ["message", "run_start", "step_start", "step", "model_start", "text", "text", "run_end", "message"]
    by = {e["type"]: e for _, e in events}
    assert events[0][1]["message"]["sender_type"] == "human"
    assert by["run_start"]["role"] == "DEV" and by["step_start"]["hint"] == "pytest -q"
    assert by["step"]["tool"] == "bash" and by["run_end"]["error"] == ""
    assert "".join(e["delta"] for _, e in events if e["type"] == "text") == "Tests pass."
    last = events[-1][1]["message"]
    assert last["sender_type"] == "agent" and last["role"] == "DEV" and last["content"] == "Tests pass."
    assert [tc["tool"] for tc in last["tool_calls"]][-1] == "bash"  # after the arrival move of the ticket


def test_the_agents_thinking_is_saved_with_its_message(client, monkeypatch):
    from app.config import settings
    from app.services import agent_graph, agent_runner

    monkeypatch.setattr(settings, "llm_api_key", "test")
    long = "x" * (agent_runner.THINKING_LIMIT + 50)

    async def graph(**kw):
        return agent_graph.GraphTurn(text="Tests pass.", limit_hit=False, model_calls=2,
                                     thinking="Run pytest first.\n\nAll green, report it.")

    monkeypatch.setattr(agent_runner, "run_graph_turn", graph)
    pid, members, _ = _seed(client)
    chat = client.post(f"/api/projects/{pid}/threads/PAY-418/chat",
                       json={"sender_member_id": members["DEV"]["id"], "message": "@dev run the tests"})
    assert chat.status_code == 200, chat.text
    saved = client.get(f"/api/projects/{pid}/threads/PAY-418/messages").json()
    agent = [m for m in saved if m["sender_type"] == "agent"][-1]
    assert agent["content"] == "Tests pass." and agent["thinking"] == "Run pytest first.\n\nAll green, report it."
    assert all(m["thinking"] == "" for m in saved if m["sender_type"] == "human")
    kept = agent_runner.keep_thinking(long)  # a long one keeps its end, the part that led to the answer
    assert kept.endswith("x" * agent_runner.THINKING_LIMIT) and kept.startswith("[first 50 characters")


def test_a_failed_turn_ends_its_live_run_with_the_error(client, monkeypatch):
    from app.config import settings
    from app.services import agent_runner, live

    monkeypatch.setattr(settings, "llm_api_key", "test")
    events: list[dict] = []
    monkeypatch.setattr(live, "publish", lambda pid, key, ev: events.append(ev))

    async def graph(**kw):
        raise RuntimeError("402 Payment Required")

    monkeypatch.setattr(agent_runner, "run_graph_turn", graph)
    pid, members, _ = _seed(client)
    with pytest.raises(RuntimeError):
        client.post(f"/api/projects/{pid}/threads/PAY-418/chat",
                    json={"sender_member_id": members["DEV"]["id"], "message": "@dev go"})
    end = next(e for e in events if e["type"] == "run_end")
    assert "402 Payment Required" in end["error"] and live.snapshot(pid, "PAY-418") == []
