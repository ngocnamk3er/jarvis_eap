# Spec MCPs: draw.io (and the spec rules)

The project specification lives in the code repository under `docs/spec/` (Markdown with rule IDs, ```mermaid
blocks, `.drawio` files under `docs/spec/diagrams/`). Two containers here support it; the Mermaid MCP has its own
folder, [../mermaid](../mermaid/README.md). All of them listen on loopback only and restart by themselves
(`restart: unless-stopped`).

| Container | Image | Port | Used by |
|---|---|---|---|
| `spec-drawio-mcp` | `jgraph/drawio-mcp` | `127.0.0.1:3001/mcp` (Bearer token) | BA and DEV agents: make `.drawio` files |
| `spec-drawio-web` | `jgraph/drawio` | `127.0.0.1:8095` | The Specification page: draw.io viewer and "Open a copy in draw.io" |

Nothing is sent to diagrams.net: the viewer and editor come from `spec-drawio-web`.

## Start

```bash
cd infra/spec-mcp
# once: a token for the draw.io MCP (kept in .env, mode 600, gitignored)
[ -f .env ] || { umask 077; echo "DRAWIO_MCP_TOKEN=$(openssl rand -hex 24)" > .env; }
docker compose up -d
```

Containers started earlier with `docker run` under the same names must go first: `docker rm -f spec-drawio-mcp
spec-drawio-web` (they keep no data).

A Dev project gets it when it is created: on the **Tools** step pick *draw.io MCP* (URL `http://127.0.0.1:3001/mcp`,
the token from `.env`). The BA and the DEV agents hold it (the **Agents** step shows it).

The frontend loads the viewer from `NEXT_PUBLIC_DRAWIO_URL` (default `http://127.0.0.1:8095`).

## Who approves a spec change

A merge request that changes anything under `docs/spec/` can be merged only after a member with the `TECH_LEAD`
role approves it at its current head commit (`backend/app/services/spec_review.py`, table `spec_approvals`). A push
after the approval makes it stale. Agents cannot approve (the REVIEWER's `mr_review` is a code review, not this).
In gitlab mode GitLab does the merge, so use CODEOWNERS (`docs/spec/ @<tech lead>`) with "code owner approval
required" there; the platform still shows the state.

## How the platform adapts the draw.io server (`backend/app/services/spec_tools.py`)

- `create_diagram` (Mermaid, draw.io XML, PlantUML or CSV in) gets an extra `save_as` argument. The
  platform writes the returned diagram to that `.drawio` file in the agent's workspace and gives the agent only
  "Saved … (N shapes, M connectors)"; the XML never passes through the model, and the app.diagrams.net link is
  dropped. `save_as` must end in `.drawio` and stay inside the agent's sandbox workspace.
- Allowed tools: `create_diagram`, `search_shapes`, `get_drawio_reference`.

## Check

```bash
docker compose ps
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8095/js/viewer-static.min.js   # 200
```
