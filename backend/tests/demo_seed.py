"""The Pay-Core demo project the platform used to create on a new database, kept for the tests only: a project
with mock Jira, six role members, their sandboxes and agents, and sample tickets. It has no repository (the platform
no longer keeps repositories of its own; code lives in GitLab)."""
from __future__ import annotations

import json
import sqlite3

from app.config import settings
from app.db import (DEFAULT_MOCK_STATUS_MAP, _add_demo_reviewer, _add_jenkins_mcp, _add_jira_mcps, _add_penpot_mcp,
                    _add_playwright_mcp, _add_spec_tools, _add_tech_lead, _move_envs_to_table, get_conn, new_id,
                    now_iso)


def seed_demo(conn: sqlite3.Connection) -> None:
    ts = now_iso()
    proj_id = "proj_pay_core"
    conn.execute(
        """INSERT INTO projects (id, name, key, description, created_at,
                                 jira_mode, jira_project_key, jira_status_map_json)
           VALUES (?, ?, ?, ?, ?, 'mock', ?, ?)""",
        (
            proj_id,
            "Pay-Core",
            "PAY",
            "Core payment & QR refund microservices platform with 4 K8s/Docker environments and role-based agents.",
            ts,
            "PAY",
            json.dumps(DEFAULT_MOCK_STATUS_MAP),
        ),
    )

    # 6 Role Members
    members = [
        ("mem_po", "Jihoon Kim", "jihoon@company.com", "PO"),
        ("mem_pm", "Trang Nguyen", "trang@company.com", "PM"),
        ("mem_ba", "Linh Tran", "linh@company.com", "BA"),
        ("mem_dev", "Nam Le", "nam@company.com", "DEV"),
        ("mem_tester", "Minh Pham", "minh@company.com", "TESTER"),
        ("mem_devops", "Huy Vo", "huy@company.com", "DEVOPS"),
    ]
    for mid, name, email, role in members:
        conn.execute(
            "INSERT INTO members (id, project_id, name, email, role) VALUES (?, ?, ?, ?, ?)",
            (mid, proj_id, name, email, role),
        )

    # One sandbox per member (agents run nowhere else)
    servers = [
        (sid, proj_id, name, "personal", "personal", owner, "sandbox", f"ws-{sid.replace('_', '-')}", 0, "sandbox",
         "", "", "/workspace/repo", "Kata sandbox", 0, "configured")
        for sid, name, owner in (("srv_u_nam", "ws-nam-dev", "mem_dev"), ("srv_u_minh", "ws-minh-qa", "mem_tester"),
                                 ("srv_u_linh", "ws-linh-ba", "mem_ba"), ("srv_u_huy", "ws-huy-ops", "mem_devops"))
    ]
    for row in servers:
        conn.execute(
            """INSERT INTO servers (
                id, project_id, name, scope, env_tier, owner_member_id,
                exec_mode, host, port, username, ssh_key_path, docker_container,
                work_dir, runtime_stack, read_only, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            row,
        )

    # Agent Configs per role member
    agent_defs = [
        ("ag_po", "mem_po", "PO", "PO Product Strategy Agent", settings.llm_default_model,
         "You are the Product Owner Agent. Clarify business requirements, define KPIs, and structure Jira epics/stories.", "srv_u_linh"),
        ("ag_pm", "mem_pm", "PM", "PM Delivery & Sprint Agent", settings.llm_default_model,
         "You are the Project Manager Agent. Track sprint milestones, identify blockers across BA/Dev/Tester/DevOps, and keep Jira updated.", "srv_u_linh"),
        ("ag_ba", "mem_ba", "BA", "BA Spec & Design Agent", settings.llm_default_model,
         "You are the Business Analyst Agent. Use the linked Jira project plus Figma MCP and Penpot MCP to produce crisp functional specs and edge-case matrices for Dev.", "srv_u_linh"),
        ("ag_dev", "mem_dev", "DEV", "Dev Coding & Server Agent", settings.llm_default_model,
         "You are the Software Engineer Agent. Implement Jira tickets directly on the developer's remote server, run Docker/pytest checks, and prepare PRs.", "srv_u_nam"),
        ("ag_tester", "mem_tester", "TESTER", "QA Automation & Test Agent", settings.llm_default_model,
         "You are the Tester Agent. Run automated API/E2E checks on the TEST server, verify acceptance criteria from BA, and report clear bug repros in Jira.", "srv_u_minh"),
        ("ag_devops", "mem_devops", "DEVOPS", "DevOps / SRE Release Agent", settings.llm_default_model,
         "You are the DevOps Agent. Inspect Docker Compose & Kubernetes health across DEV/TEST/STAGING/PROD and verify safe rollouts.", "srv_u_huy"),
    ]
    for aid, mid, role, dname, model, prompt, srv_id in agent_defs:
        conn.execute(
            """INSERT INTO agent_configs (
                id, project_id, member_id, role, display_name, model, system_prompt, default_server_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (aid, proj_id, mid, role, dname, model, prompt, srv_id),
        )

    # Role-tailored MCP Server Presets
    mcp_presets = [
        # BA
        # BA's design tool: the real Penpot MCP is set up by _add_penpot_mcp
        ("mem_ba", "Confluence MCP", "Docs", "http", "", "Publish functional specification pages", 0, ["create_page", "search_docs"]),
        # TESTER: the real Playwright MCP is set up by _add_playwright_mcp
        # DEV / DEVOPS: git runs through bash; branches and MRs through the project's code host (mr_* tools).
        # PO & PM
        ("mem_po", "Confluence MCP", "Docs", "http", "", "Draft PRDs and product roadmaps", 1, ["create_page", "search_docs"]),
        ("mem_pm", "Slack / Teams MCP", "Comms", "http", "", "Post automated sprint and release updates", 1, ["post_summary"]),
    ]
    for mid, name, cat, transport, url, desc, enabled, tools in mcp_presets:
        conn.execute(
            """INSERT INTO mcp_servers (
                id, member_id, name, category, transport, url, description, enabled, headers_json, discovered_tools_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (new_id("mcp"), mid, name, cat, transport, url, desc, enabled, "{}", json.dumps(tools)),
        )

    # Sample Tickets
    tickets = [
        ("tkt_412", proj_id, "PAY-412", "Add QR Refund Retry & Idempotency Key",
         "Retry QR refund up to 3 times using X-Refund-Key idempotency lock and verify on TEST server.", "dev", "High", "DEV", ts),
        ("tkt_415", proj_id, "PAY-415", "Merchant Settlement Export (CSV/PDF)",
         "Pull Figma & Penpot export modal states and produce API specification for Dev.", "spec", "Medium", "BA", ts),
        ("tkt_409", proj_id, "PAY-409", "Card Tokenization Rotation Webhook QA",
         "Run Playwright + API regression suite on TEST server before staging promotion.", "test", "High", "TESTER", ts),
        ("tkt_405", proj_id, "PAY-405", "Rollout v2.4.0-rc2 to Staging K8s Cluster",
         "Verify STAGING pods and ArgoCD diff before scheduling guarded production release.", "release", "High", "DEVOPS", ts),
        ("tkt_418", proj_id, "PAY-418", "Support Split Payment with Loyalty Points",
         "Define epic scope, user stories, and KPI acceptance criteria.", "backlog", "Medium", "PO", ts),
    ]
    for t in tickets:
        conn.execute(
            """INSERT INTO tickets (
                id, project_id, jira_key, title, description, stage, priority, active_role, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            t,
        )

    # Initial conversation history on PAY-412
    conn.execute(
        """INSERT INTO thread_messages (
            id, project_id, thread_key, sender_type, sender_name, role, content, tool_calls_json, target_server_id, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            new_id("msg"),
            proj_id,
            "PAY-412",
            "agent",
            "BA Spec & Design Agent (Linh)",
            "BA",
            "Synced Jira PAY-412 and reviewed the Figma/Penpot refund modal specs. Acceptance criteria: retry up to 3 times with idempotency key `X-Refund-Key`, prevent duplicate payouts, and verify unit + E2E tests. Ready for **@dev** on `srv-nam-dev`.",
            json.dumps([
                {
                    "tool": "jira_get_issue",
                    "summary": "Loaded PAY-412 acceptance criteria",
                    "output": "PAY-412 [High] — Sprint 24 · QR Refund Retry & Idempotency",
                    "ok": True,
                },
                {
                    "tool": "mcp:Figma MCP/get_frame_nodes",
                    "summary": "Extracted RefundFlow/RetryState UI states",
                    "output": "States: idle, retrying(1..3), success, timeout_fallback",
                    "ok": True,
                },
            ]),
            "srv_u_nam",
            ts,
        ),
    )
    conn.execute(
        "INSERT INTO threads (project_id, thread_key, active_role, updated_at) VALUES (?, 'PAY-412', 'BA', ?)",
        (proj_id, ts),
    )
    _add_demo_reviewer(conn)
    _add_jenkins_mcp(conn)
    _add_jira_mcps(conn)
    _add_playwright_mcp(conn)
    _add_penpot_mcp(conn)
    _add_spec_tools(conn)
    _add_tech_lead(conn)
    _move_envs_to_table(conn)


def seed_demo_project() -> None:
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM projects WHERE id = 'proj_pay_core'").fetchone():
            seed_demo(conn)
