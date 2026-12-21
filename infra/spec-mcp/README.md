# Spec MCPs: Mermaid and draw.io

The project specification lives in the code repository under `docs/spec/` (Markdown with rule IDs, ```mermaid
blocks, `.drawio` files under `docs/spec/diagrams/`). Three containers support it. All of them listen on loopback
only and restart by themselves (`--restart unless-stopped`).

| Container | Image | Port | Used by |
|---|---|---|---|
| `spec-mermaid-mcp` | `susuperli/mcp-mermaid` | `127.0.0.1:1122/mcp` | BA and DEV agents: render a Mermaid block to check it |
| `spec-drawio-mcp` | `jgraph/drawio-mcp` | `127.0.0.1:3001/mcp` (Bearer token) | BA and DEV agents: make `.drawio` files |
| `spec-drawio-web` | `jgraph/drawio` | `127.0.0.1:8095` | The Specification page: draw.io viewer and "Open a copy in draw.io" |

Nothing is sent to mermaid.ink or diagrams.net: Mermaid renders inside its container, and the viewer and editor
come from `spec-drawio-web`.

## Start

```bash
cd infra/spec-mcp
# once: a token for the draw.io MCP (kept in .env, mode 600, gitignored)
[ -f .env ] || { umask 077; echo "DRAWIO_MCP_TOKEN=$(openssl rand -hex 24)" > .env; }
set -a && . ./.env && set +a

docker run -d --name spec-mermaid-mcp --restart unless-stopped -p 127.0.0.1:1122:1122 \
  susuperli/mcp-mermaid node build/index.js -t streamable -p 1122
docker run -d --name spec-drawio-mcp --restart unless-stopped -p 127.0.0.1:3001:3001 \
  -e AUTH_TOKEN="$DRAWIO_MCP_TOKEN" jgraph/drawio-mcp
docker run -d --name spec-drawio-web --restart unless-stopped -p 127.0.0.1:8095:8080 jgraph/drawio
```

The backend adds a "Mermaid MCP" and a "draw.io MCP" for the BA and the DEV on startup (`_add_spec_tools` in
`backend/app/db.py`); the draw.io token is read from `.env` here. After the first start, press **Discover** on both in
*My Agent & MCPs* (or `POST /api/mcps/{id}/discover`) so the agents get the tool schemas.

The frontend loads the viewer from `NEXT_PUBLIC_DRAWIO_URL` (default `http://127.0.0.1:8095`).

## Who approves a spec change

A merge request that changes anything under `docs/spec/` can be merged only after a member with the `TECH_LEAD`
role approves it at its current head commit (`backend/app/services/spec_review.py`, table `spec_approvals`). A push
after the approval makes it stale. Agents cannot approve (the REVIEWER's `mr_review` is a code review, not this).
In gitlab mode GitLab does the merge, so use CODEOWNERS (`docs/spec/ @<tech lead>`) with "code owner approval
required" there; the platform still shows the state.

## How the platform adapts the two servers (`backend/app/services/spec_tools.py`)

- **Mermaid** `generate_mermaid_diagram` always renders a PNG: the image goes back to the agent (and the thread), or
  the syntax error with its line. The agent cannot choose another output type.
- **draw.io** `create_diagram` (Mermaid, draw.io XML, PlantUML or CSV in) gets an extra `save_as` argument. The
  platform writes the returned diagram to that `.drawio` file in the agent's workspace and gives the agent only
  "Saved … (N shapes, M connectors)"; the XML never passes through the model, and the app.diagrams.net link is
  dropped. `save_as` must end in `.drawio` and stay inside the workspace of a local server.
- Allowed tools: `generate_mermaid_diagram`; `create_diagram`, `search_shapes`, `get_drawio_reference`.

## Check

```bash
docker ps --filter name=spec- --format '{{.Names}} {{.Status}}'
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8095/js/viewer-static.min.js   # 200
```
