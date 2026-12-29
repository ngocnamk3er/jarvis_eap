# Playwright MCP

One container, `playwright-mcp` (image `mcr.microsoft.com/playwright/mcp:v0.0.88`), on `127.0.0.1:8931/mcp`. The
TESTER agent uses it to test a web page as a user would: open it, read the page (accessibility snapshot), click,
type, take screenshots. Without it a TESTER can only `curl` an environment and cannot tell that a page does nothing
(2026-12-28: a todo page whose script did not parse passed every agent). No token, no data; it restarts by itself
(`restart: unless-stopped`).

## Start

```bash
cd infra/playwright
docker compose up -d
```

The image is ~451 MB to download (~1.2 GB unpacked); from `mcr.microsoft.com` it took 15–20 minutes here.

**"OCI image index found" on pull.** `v0.0.88` is an OCI image index (a list of the amd64 and arm64 images). An old
Docker Engine, an old Podman/containerd, or a registry proxy or mirror (Nexus, Harbor, a company mirror) that does
not handle OCI indexes refuses it with that message. Pull the single-platform tag instead (the registry serves it as
a plain Docker v2 manifest to old clients) and give it the name the compose file uses:

```bash
docker pull mcr.microsoft.com/playwright/mcp:v0.0.88-amd64      # an ARM machine: v0.0.88-arm64
docker tag mcr.microsoft.com/playwright/mcp:v0.0.88-amd64 mcr.microsoft.com/playwright/mcp:v0.0.88
docker compose up -d
```

The lasting fix is a newer Docker, or a mirror that accepts OCI indexes.

Before 2026-12-28 it ran as `npx @playwright/mcp` on the host (a command in `README.md`). Stop
that one first if it is still running: both use port 8931.

## In a project

A Dev project gets it when it is created: on the **Tools** step, *Browser for the Tester* → *Playwright MCP*, URL
`http://127.0.0.1:8931/mcp`. The form picks it by default. A product verification project has it as its required
*Browser*. The TESTER holds it (and the PENTEST agent in a product verification project).

The tools are fixed when a project is created: a project made without it (every project before 2026-12-28) has no
browser, and its TESTER reports the UI criteria it could not do as "not verified (no browser)".

The container must be running when a project is created: the setup step "MCP tools: list their functions" asks it
for its tools (it fails with Retry otherwise).

## What the browser may open (`--allowed-origins`)

Every other request is refused (`blockedbyclient`). Allowed now:

| Origin | What |
|---|---|
| `http://192.168.67.1:*` | Environments of projects with **Docker on this machine** as CD (Environment URL `http://192.168.67.1:{node_port}`) |
| `http://192.168.77.2:*` | Environments on the ArgoCD cluster `pay-mvp` (Environment URL `http://192.168.77.2:{node_port}`) |

The browser runs in the container, so `localhost` there is the container itself: an Environment URL with `localhost`
cannot be tested (use this machine's address on the `kata-poc` network, `192.168.67.1`, which the sandboxes reach
too). A project whose Environment URL uses another host: add it to `--allowed-origins` in `docker-compose.yml`
(`;`-separated, `http://host:*` allows every port), then `docker compose up -d`.

`192.168.67.1:*` also lets the browser open this machine's other services on that address (GitLab on 8929, without
a login). The platform itself (`127.0.0.1:3000`, `:8000`) is not reachable from the container.

## How the platform adapts it

- Each tool is its own function for the agent (`playwright__browser_navigate`, `playwright__browser_click`, …).
  `browser_run_code_unsafe`, `browser_file_upload` and `browser_drop` are not allowed (`PLAYWRIGHT_BLOCKED_TOOLS` in
  `backend/app/db.py`).
- Inside one agent turn all calls share one MCP session, so the page stays open between steps; `--isolated` gives
  each session a fresh browser profile.
- Screenshots come back in the tool result (`--image-responses=allow`): the platform saves them
  (`/api/screenshots/…`), shows them in the thread and sends them to the model when it accepts images.
- Snapshots, console messages and screenshots all come back in the tool result. The server also writes each
  snapshot and screenshot under `/home/node/.playwright-mcp` in the container; nothing reads them there, and
  `docker compose up -d --force-recreate` clears them.

## One container for every TESTER: sessions, memory, cleanup

There is one `playwright-mcp` for the whole platform, shared by the TESTERs of every project. Each agent turn opens
its own MCP session, and with `--isolated` each session gets a browser of its own with an empty profile: no
cookies, pages or storage of another session. Two TESTERs working at once have two browsers.

Measured on this machine (2026-12-28, the QB todo page):

| When | Container memory | Chromium processes |
|---|---|---|
| Idle | ~75–83 MB | 0 |
| 1 session with a page open | ~224 MB | 11 |
| 2 sessions | ~276 MB | 14 |
| 3 sessions | ~324 MB | 16 |
| After the sessions ended | ~83 MB | 0 |

So the first session costs ~150 MB and each further one ~50 MB for a light page (more for a heavy one). It runs on
this machine's Docker, not in the `kata-poc` node, so it takes nothing from the agents' sandboxes (4 GB there).

When a turn ends the platform ends its MCP sessions (`DELETE`, `mcp_session_scope` in
`backend/app/services/mcp_client.py`), and ending a session closes its browser even if the agent never called
`browser_close` (checked). The gap: a backend that dies in the middle of a turn sends no `DELETE`, and that
session's browser stays. `docker restart playwright-mcp` clears it. The container has no memory limit; add
`mem_limit` to `docker-compose.yml` to cap it.

## Check

```bash
docker compose ps
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8931/mcp \
  -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"check","version":"1"}}}'   # 200
docker exec playwright-mcp node -e "fetch('http://192.168.67.1:8929').then(r => console.log(r.status))"   # 200: the environments' host is reachable
```
