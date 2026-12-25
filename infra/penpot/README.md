# Penpot for the BA agent

Self-hosted Penpot 2.18 with Penpot's official MCP server, used by the BA agent to draw wireframes.
Everything listens on localhost only.

| What | Where |
|---|---|
| Penpot UI | http://localhost:9001 |
| MCP (Streamable HTTP) | http://127.0.0.1:4401/mcp?userToken=<MCP key> (also via http://localhost:9001/mcp/stream) |
| Plugin WebSocket | 127.0.0.1:4402 (the open Penpot tab connects here) |
| Mail catcher (Mailpit) | http://localhost:8025 |

`docker-compose.yaml` is upstream `penpot/penpot docker/images/docker-compose.yaml` with: localhost-only ports,
MCP ports published, the secret key read from `.env`, telemetry off, `restart: unless-stopped`.

## How the MCP works here

Penpot's MCP server does not edit files itself. Each tool call goes over a WebSocket to the "MCP plugin" running
inside an open Penpot workspace tab of the same user, and runs there. So something must keep a tab open:
`bridge/bridge.mjs` runs a headless Chromium logged in as the bot account, opens the design file in
`bridge/target.json`, and reopens it if the plugin disconnects, the page crashes or the session expires.
Without the bridge, Penpot MCP calls fail ("no connected plugin").

Tools: `high_level_overview`, `execute_code` (JavaScript against the Penpot plugin API), `penpot_api_info`,
`export_shape` (returns a PNG, which the platform shows in the thread and passes to the model).

## Accounts and secrets (`.env`, mode 600, not to be committed)

- `PENPOT_SECRET_KEY`: random, generated once before the first start:
  `python3 -c 'import secrets; print(secrets.token_urlsafe(64))'`. Changing it later logs everyone out and probably
  voids the bot's MCP key: avoid.
- `PENPOT_BOT_EMAIL` / `PENPOT_BOT_PASSWORD`: the "Jarvis Design Bot" account (random password, `openssl rand -hex
  16`; register the bot at http://localhost:9001 with it).
- `PENPOT_BOT_MCP_KEY`: the bot's MCP key (Penpot access token of type `mcp`). It is also stored in the platform DB
  as the BA's "Penpot MCP" credential (Agent Studio → URL param `userToken`), shown masked.

The bot owns the design file "Pay-Core — BA designs" in its Drafts. To look at the designs as yourself,
register your own account at http://localhost:9001 (email verification is off) and have the bot invite you to its
team, or log in as the bot.

## Start / stop

```bash
docker compose -p penpot up -d          # restarts by itself after a reboot
cd bridge && npm install && set -a && . ../.env && set +a && node bridge.mjs   # must be restarted after a reboot
docker compose -p penpot down           # keeps data (named volumes penpot_postgres_v15, penpot_assets)
```
