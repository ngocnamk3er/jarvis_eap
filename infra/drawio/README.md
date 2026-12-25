# draw.io: MCP and viewer

Two containers for the `.drawio` files of a project's spec (`docs/spec/diagrams/` in the code repository). Both
listen on loopback only and restart by themselves (`restart: unless-stopped`). The Mermaid MCP has its own folder,
[../mermaid](../mermaid/README.md).

| Container | Image | Port | Used by |
|---|---|---|---|
| `drawio-mcp` | `jgraph/drawio-mcp` | `127.0.0.1:3001/mcp` | BA and DEV agents: make `.drawio` files |
| `drawio-web` | `jgraph/drawio` | `127.0.0.1:8095` | The Specification page: draw.io viewer and "Open a copy in draw.io" |

Nothing is sent to diagrams.net: the viewer and editor come from `drawio-web`.

## Start

```bash
cd infra/drawio
docker compose up -d
```

No token: the MCP listens on loopback only, keeps no data and writes no files (the platform writes the `.drawio`
file itself), so a bearer token would protect nothing worth it. Until 2026-12-25 it had one (`DRAWIO_MCP_TOKEN` in
`.env` here); a backup from before then may still carry that `.env`, which is no longer read.

Before 2026-12-25 this folder was `infra/spec-mcp` and the containers were `spec-drawio-mcp` and `spec-drawio-web`
(earlier still, started with `docker run`). Remove those first if they are still there: `docker rm -f
spec-drawio-mcp spec-drawio-web` (they keep no data).

## In a project

A Dev project gets it when it is created: on the **Tools** step, *Editable diagrams* → *draw.io MCP*, URL
`http://127.0.0.1:3001/mcp`. The BA and the DEV agents hold it (the **Agents** step shows
it).

The frontend loads the viewer from `NEXT_PUBLIC_DRAWIO_URL` (default `http://127.0.0.1:8095`).

## How the platform adapts the MCP (`backend/app/services/spec_tools.py`)

- `create_diagram` (Mermaid, draw.io XML, PlantUML or CSV in) gets an extra `save_as` argument. The platform writes
  the returned diagram to that `.drawio` file in the agent's workspace and gives the agent only "Saved … (N shapes,
  M connectors)"; the XML never passes through the model, and the app.diagrams.net link is dropped. `save_as` must
  end in `.drawio` and stay inside the agent's sandbox workspace.
- Allowed tools: `create_diagram`, `search_shapes`, `get_drawio_reference`.

## Check

```bash
docker compose ps
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8095/js/viewer-static.min.js   # 200
```
