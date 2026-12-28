# Jarvis Engineering Platform — MVP

> Picking this up again? Read [docs/HANDOVER.md](docs/HANDOVER.md) first (state, restart steps, open decisions).

An agent-native multi-role engineering web platform built with **Next.js (Light/Dark theme)** + **FastAPI** + **Postgres** + **LangGraph agents (LangChain `create_agent` + deepagents middleware)** + **Kata sandboxes (one microVM per agent)** + **HTTP MCP Client**.

## Key Capabilities
- **Start Here Guided Home** — Clear 3-step onboarding so any team member immediately understands the workflow.
- **One Workspace per Project, linked to one Jira project** — The project's board, its threads and every agent read and update that Jira project through one project-level connection (Jira Cloud with email + API token, Jira Server/DC with a PAT, or a built-in mock Jira for demos). The workspace has a project thread plus one thread per Jira issue; servers, terminal and files are shared across the project.
- **Agent loop (LangGraph)** — Each agent turn is a LangChain `create_agent` graph on LangGraph, talking to any OpenAI-compatible endpoint (OpenRouter by default). Each role keeps its own conversation per thread in a SQLite checkpoint (`backend/data/checkpoints.sqlite`, only the latest checkpoint per thread): its earlier tool calls and results stay with it, and each turn adds only the thread messages it has not seen. deepagents' summarization middleware compacts a conversation past ~60k tokens, and its tool-call patcher repairs calls a crash left unanswered. A turn has 24 model calls, a warning 4 before the end, then one call without tools for a report. Code: `backend/app/services/agent_graph.py`.
- **Agent tools** — `bash` on the attached server, merge-request tools on the project's code host (by role), and every tool of the member's MCP servers as its own function named `<server>__<tool>` (`jira__getJiraIssue`, `playwright__browser_navigate`, `penpot__execute_code`…), with the server's own input schema. An MCP's allowlist (Agent Studio) limits which of its tools agents may call.
- **Jira through MCP** — Agents have no built-in Jira tools: every member gets a "Jira MCP" preset. With the mock Jira it points at the platform's own mock Jira MCP server (`POST /mcp/jira/{project_id}`), whose tools have the same names and arguments as Atlassian's Rovo MCP (`searchJiraIssuesUsingJql`, `getJiraIssue`, `createJiraIssue`, `editJiraIssue`, `addOrEditJiraIssueComment`, `transitionJiraIssue`…). Moving to Jira Cloud later means pointing that preset at `https://mcp.atlassian.com/v1/mcp` with the bot's credentials. The platform still moves statuses on handoff itself.
- **TESTER sees the screen (Playwright MCP)** — The TESTER's "Playwright MCP" drives a real headless Chromium: open pages, read the accessibility snapshot, click, type, take screenshots. Inside one agent turn all calls share one MCP session, so the page stays open between steps. Screenshots returned by any MCP tool are saved (`/api/screenshots/…`), shown in the thread, and sent to the model as images when the agent's model accepts images (TESTER and BA use `deepseek/deepseek-v4.1-flash`). Unsafe tools (`browser_run_code_unsafe`, file upload, drop) are not allowed; the server only accepts the platform's own origins (`--allowed-origins`).
- **BA draws in Penpot (Penpot MCP)** — A self-hosted Penpot (`infra/penpot`, http://localhost:9001) with Penpot's official MCP server. The BA draws wireframes as boards in the project's design file (`execute_code` against the Penpot plugin API), checks them with `export_shape` (the image comes back to the model), and summarises them on the ticket. Penpot's MCP works through an open Penpot tab, so `infra/penpot/bridge` keeps one open (headless, logged in as the "Jarvis Design Bot" account). See [infra/penpot/README.md](infra/penpot/README.md).
- **Specification in the repository (Mermaid + draw.io MCPs)** — `docs/spec/` in the project repository is the spec: Markdown with rule IDs (`R-REF-4`), ```mermaid blocks and `.drawio` files. The BA writes it on the ticket branch and the DEV continues on the same branch, so spec and code reach main in one merge request; the REVIEWER checks the code against it. Disagreements and product decisions go to a human (`decisions.md`). Every merge request that changes `docs/spec/` needs the **Tech Lead's approval** of its last commit before a maintainer can merge it (a person with the `TECH_LEAD` role, no agent; demo: Hai Dang; a later push needs a new approval; agents cannot give it). The approve button is on the MR in *Code & Reviews* and on the *Specification* page when an MR is selected. The BA and the DEV get a self-hosted Mermaid MCP (renders a block to check it) and draw.io MCP (`save_as` writes the `.drawio` file into the workspace). The **Specification** page shows the spec at main or at any open MR branch, with Mermaid and draw.io rendered locally. In GitLab the merge itself is GitLab's: add CODEOWNERS (`docs/spec/ @<tech lead>`) with code-owner approval required; the platform still shows the state (`backend/app/services/spec_review.py`). See [infra/mermaid/README.md](infra/mermaid/README.md) and [infra/drawio/README.md](infra/drawio/README.md).
- **Coordination** — In a ticket thread, an agent passes the ticket on with `handoff`; the next agent starts at once (up to 3 in a row), except work for DEVOPS or on STAGING/PRODUCTION, which waits for a human to approve it in the thread. The project thread is answered by the PM agent as coordinator: it has no shell, and gives one ticket at a time to a role agent with `delegate` (objective, what to report, boundaries); that agent works in the ticket's thread and reports back. Other agents' messages reach a model as `[colleague]` messages, never as its own.
- **Projects from templates** — A new platform has no projects. Each one is made from a template with its tools fixed at creation: a **Dev** project (GitLab, Jenkins, optional CD (ArgoCD, or Docker on the platform's machine) with its environments, Penpot / Mermaid / draw.io, and the role agents) or a **product verification** project (a link to test and its scope, Playwright, Tester and Pentest agents, no repository). Each agent's sandbox is started, and the repository cloned into it, as the project is created. The shared tools it needs first ([infra/README.md](infra/README.md) lists them all): [infra/gitlab](infra/gitlab/README.md), [infra/jenkins](infra/jenkins/README.md) (user `jarvis-agent` + API token), [infra/deploy](infra/deploy/README.md) (cluster, registry, ArgoCD account); the platform makes each project's repositories, jobs and ApplicationSet.
- **Code review and merge** — The repository is in GitLab: a GitLab project with a bot token (Developer role; CI = commit statuses from the platform's own build or Jenkins). The platform keeps no repository of its own. DEV pushes a `PAY-xxx-…` branch with bash, opens a merge request (`mr_create`) and hands off to the `REVIEWER` agent, which has no shell: it reads the MR, CI result and diff (`mr_get`, `mr_diff`, `repo_read_file`) and gives a verdict (`mr_review`), handing back to DEV on request-changes. **No agent can merge**: the default branch is protected, and a human maintainer merges in GitLab; the platform notices the merge. After the merge, QA on the TEST server waits for a human to approve it in the ticket thread.
- **Role-Based Multi-Agent System** — `PO`, `PM`, `BA`, `DEV`, `REVIEWER`, `TESTER`, `DEVOPS` agents with `@mention` handoffs (`@ba`, `@dev`, `@reviewer`, `@tester`, `@devops`) that switch the target server and move the Jira issue to the status mapped to that role (Jira Connection → Status on handoff). The move happens when the work arrives, before the agent acts, and never reopens a done ticket or sends work in progress back to the backlog.
- **Jenkins MCP** — The Jenkins on this machine has the official MCP Server plugin (`http://localhost:8080/mcp-server/mcp`). DEVOPS and REVIEWER get a preset of read tools (jobs, builds, logs, test results). No agent may call `triggerBuild` or any other write tool (`createPipeline`, `replayBuild`...): DEVOPS releases with the platform's own `release` tool below, because the Jenkins token is all-powerful while Jenkins uses "logged-in users can do anything". Turn it on in My Agent & MCPs: user + Jenkins API token → Save auth → Ping → ON. Credentials stay on the platform server; the browser only sees a mask.
- **Platform build (default CI)** — No CI server: `backend/app/services/builder.py` tests every merge request head in the test image with Docker on the platform's machine (status `jarvis-ci` on the commit), and after each merge tests, builds `<key>-app:<sha>` and sets that version in the GitOps overlays of the CI-deployed environments; releases set the target's overlay. Builds and logs are in Deployments. Jenkins below stays available as the second CI choice.
- **Deploy: Jenkins + ArgoCD (GitOps)** — No agent deploys with a shell. Environments are data (Deployments → Environments): each is either deployed by CI after every merge or released from another one, may be the QA environment, and may be protected (named roles approve each version). Adding one writes `overlays/<name>` to the GitOps repo and an ArgoCD ApplicationSet brings it up; removing one tears it down. **Docker instead of ArgoCD:** the same GitOps repo and Jenkins jobs, but the image stays on this machine (no registry, no cluster) and the platform (`backend/app/services/docker_cd.py`) runs one container per environment, `jarvis-<key>-<env>`, matching the overlays every 15 s. A human merge in GitLab triggers the project's Jenkins `<key>-ci` (test → build and push → new tag in the CI-deployed environments). After QA, a human approves the DEVOPS handoff and the DEVOPS agent calls `release(<env>)`: the platform checks the rules (one release per turn; a protected environment only with an unused approval for exactly that version) and starts `<key>-promote` with `FROM/TO/TAG`. The **Deployments** view shows what each environment runs, what is ready to release, approvals and the latest Jenkins builds. Setup: [infra/deploy/README.md](infra/deploy/README.md).
- **Per-User Customizable MCP Studio** — Each role configures their own MCP servers for services outside the server (Jira, Playwright, Penpot, Jenkins, or any custom Streamable-HTTP MCP URL with live JSON-RPC `tools/list` discovery). Credentials (Bearer, Basic, or a URL parameter such as Penpot's `?userToken=`) are stored on the platform server and shown masked. Anything that runs on the server (docker, kubectl, psql, pytest) goes through the agent's single `bash` tool instead.
- **Agents run only in sandboxes** — Every agent works in its own sandbox pod in the cluster (default runtime, locked down: uid 1000, no capabilities, no API token; Kata VMs until 2026-12-28) (`infra/sandbox/README.md`), with the project cloned from GitLab, a browser terminal, file editor and web preview. Nothing an agent runs touches the platform's machine or a shared server; environments are reached only through Jenkins and ArgoCD.
- **A model is required** — Set `LLM_API_KEY` (and `LLM_BASE_URL`, `LLM_MODEL`) in `backend/.env`. Without one the agents only answer that no model is configured.

## Quick Start

### 0. Database (Postgres — 127.0.0.1:5433)
```bash
cd jarvis-platform-mvp/infra/postgres
(umask 077; echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)" > .env)   # once
docker compose up -d
# backend/.env: DATABASE_URL=postgresql://jarvis:<that password>@127.0.0.1:5433/jarvis
```
The backend creates its tables on start. Tests use their own database `jarvis_test` on the same server. More (backup, restore, looking inside): [infra/postgres/README.md](infra/postgres/README.md).

### 1. Backend (FastAPI — port 8000)
```bash
cd jarvis-platform-mvp/backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload --reload-dir app   # not data/: agents edit files there
# the mock Jira MCP the agents use, in its own process (a backend restart does not cut agents off from Jira)
.venv/bin/uvicorn app.jira_mcp_server:app --host 127.0.0.1 --port 8011
```

### 2. Frontend (Next.js — port 3000)
```bash
cd jarvis-platform-mvp/frontend
npm install
npm run dev
```

Open `http://127.0.0.1:3000`.

### 3. Optional services (each runs as its own long-lived process; restart them after a reboot)
```bash
# Playwright MCP for the TESTER (port 8931)
mkdir -p backend/data/playwright-out && cd backend/data/playwright-out
npx -y @playwright/mcp@0.0.88 --port 8931 --host 127.0.0.1 --headless --isolated --caps vision \
  --image-responses allow --output-dir "$PWD" \
  --executable-path ~/.cache/ms-playwright/chromium-1228/chrome-linux64/chrome \
  --allowed-origins "http://127.0.0.1:3000;http://localhost:3000;http://127.0.0.1:8090;http://localhost:8090;http://192.168.77.2:30081;http://192.168.77.2:30082;http://192.168.77.2:30083"

# Penpot + its MCP (docker, restarts by itself) and the bridge tab (node, needs restarting)
cd infra/penpot && docker compose -p penpot up -d
cd bridge && set -a && . ../.env && set +a && node bridge.mjs

# Spec MCPs: docker, restart by themselves. Mermaid: infra/mermaid/README.md; draw.io + viewer: infra/drawio/README.md

# Deploy cluster: pay-mvp (ArgoCD). The registry restarts by itself.
minikube start -p pay-mvp --keep-context

# Workspace sandboxes; they clone from GitLab. See infra/sandbox/README.md (detach the pay-mvp network first)
docker network disconnect pay-mvp kata-poc 2>/dev/null || true
minikube start -p kata-poc --keep-context && docker network connect --ip 192.168.77.3 pay-mvp kata-poc
# Previews of web servers running in sandboxes (Servers → Preview): http://<port>--<sandbox>.localhost:8102
cd backend && .venv/bin/uvicorn app.preview:app --host 127.0.0.1 --port 8102
```
