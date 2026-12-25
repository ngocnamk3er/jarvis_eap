# Mermaid MCP

One container, `mermaid-mcp` (image `susuperli/mcp-mermaid`), on `127.0.0.1:1122/mcp`. The BA and DEV agents use
it to render a ```mermaid block from `docs/spec/` and check it before committing. It renders inside the container:
nothing is sent to mermaid.ink. No token, no data; it restarts by itself (`restart: unless-stopped`).

The draw.io MCP and the draw.io viewer are separate: [../spec-mcp/README.md](../spec-mcp/README.md).

## Start

```bash
cd infra/mermaid
docker compose up -d
```

Before 2026-12-25 the container was part of `infra/spec-mcp` under the name `spec-mermaid-mcp`; remove that one
first if it is still there: `docker rm -f spec-mermaid-mcp`.

## In a project

A Dev project gets it when it is created: on the **Tools** step, *Diagram check* → *Mermaid MCP*, URL
`http://127.0.0.1:1122/mcp` (the default). The BA and the DEV agents hold it (the **Agents** step shows it).

## How the platform adapts it (`backend/app/services/spec_tools.py`)

Only `generate_mermaid_diagram` is allowed, and it always renders a PNG: the image goes back to the agent (and the
thread), or the syntax error with its line. The agent cannot choose another output type.

## Check

```bash
docker compose ps
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:1122/mcp \
  -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"check","version":"1"}}}'   # 200
```
