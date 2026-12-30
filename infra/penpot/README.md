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

## How the MCP works here: why a bridge and a bot account

Penpot's MCP server does not edit files itself. Each tool call goes over a WebSocket (port 4402) to the "MCP plugin"
running inside an open Penpot workspace tab of **the same user as the MCP key**, and runs there, against the Penpot
plugin API:

```
BA agent → Penpot MCP :4401 → WebSocket :4402 → MCP plugin in an open Penpot tab → the design file
```

**The bridge** (`bridge/bridge.mjs`): something must keep that tab open all the time, and no person does. The bridge
runs a headless Chromium, logs in, opens the design file in `bridge/target.json` and watches the plugin's status. It
logs in again when the session expires (the workspace redirects to the login page), and reopens the tab when the
plugin disconnects or the page crashes. Without the bridge there is no tab to forward to, and every Penpot MCP call
fails with "no connected plugin".

**The bot account** ("Jarvis Design Bot"): the MCP key (`userToken`, a Penpot access token of type `mcp`) belongs to
one Penpot user, and the server forwards calls only to a tab of that user, so the bridge must log in as the key's
owner. That owner is a dedicated account, not a person's, because:

- the bridge logs in by itself, so it needs the password in `.env` (`PENPOT_BOT_EMAIL` / `PENPOT_BOT_PASSWORD`);
  a person's password does not belong there;
- the agents' edits stay apart from people's work: the design file is in the bot's Drafts;
- people look at the designs as the bot, or from their own account once the bot invites them to its team.

All projects share that one design file; the BA names each board `<ISSUE-KEY> <screen>`, so a project's boards are
told apart by their key.

Two things to know on another machine:

- The bridge is a plain process, not a container: after a reboot start it again by hand (see Start / stop).
- It looks for Chromium at `~/.cache/ms-playwright/chromium-1228/chrome-linux64/chrome`. Where that build is not
  there, set `CHROME_PATH` to a Chromium or Chrome binary before `node bridge.mjs` (or install it with
  `npx playwright install chromium` and point `CHROME_PATH` at the build it downloads).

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

The bot's Drafts hold two design files:

| File | What | Open in the bridge |
|---|---|---|
| "Jarvis — BA designs" | The BA's file since 2026-12-29 (created empty for the projects after Pay-Core) | Yes, Page 1 |
| "Pay-Core — BA designs" | The old file: `PAY-…` boards on Page 1, and the page "EAP × Jarvis — tích hợp" (EAP design) | No, kept as it is |

To look at the designs as yourself, register your own account at http://localhost:9001 (email verification is off)
and have the bot invite you to its team, or log in as the bot.

## What the agent is told, and what it gets whole

- Penpot's guide (`high_level_overview`, ~29 000 characters) and API pages (`penpot_api_info`) reach the model whole
  (`MCP_OUTPUT_LIMITS` in `backend/app/services/agent_runner.py`); other tools are cut at 4000 characters, saying so.
  Before 2026-12-29 the guide was cut at 4000 and agents guessed the API.
- A BA with the Penpot MCP gets `PENPOT_CHEAT_SHEET` (same file) in its prompt: board, text, fills, positions, fonts,
  `storage`, each line run on Penpot 2.18. After a Penpot upgrade, run its snippets again on a scratch board.
- `storage` (kept between `execute_code` calls) lives in the bridge's Penpot tab: every BA of every project shares it,
  and restarting the bridge empties it (checked 2026-12-29; the design itself is kept). The cheat sheet has agents key
  it by ticket and find their boards by name in later turns.
- A failed `execute_code` comes back as text "Tool execution failed: …" without `isError`; the platform counts it as
  failed (ERR in the thread). It also gets a "Hint:" line for known mistakes (`PENPOT_ERROR_HINTS` in
  `agent_runner.py`).
- New screens go through the platform tool `penpot_draw_svg` (`backend/app/services/penpot_svg.py`): the model writes
  one SVG per screen; rect/circle/ellipse, text and base64 PNG/JPEG/GIF/WebP images become native Penpot layers named
  by their SVG ids (texts stay editable, in Penpot's default font); paths, lines, polygons, `use`, gradients and
  rotated groups go through `createShapeFromSvg`. What it cannot draw comes back as a "Not drawn as written" list.
- Everything sent to `createShapeFromSvg` is checked first (path and points grammar, transforms, ids): on 2.18 the
  malformed path `M350 40 l20 -20 l20 20 z34A` loops until the bridge's tab crashes, and boards not yet saved are lost.
  An `<image>` inside the import gives a group Penpot cannot read back, so images are uploaded with `uploadMediaData`.
- The MCP server refuses requests over ~100 KB (413), so big screens are sent in parts of ≤ 60 KB / 250 layers.
- Text offsets (baseline, middle, larger first tspan) were measured against Chromium with Source Sans Pro on 2.18;
  recheck them after a Penpot upgrade.

## The design file: `bridge/target.json`

`target.json` tells the bridge which file to keep open: `teamId`, `fileId` and `pageId` make the workspace URL
`http://localhost:9001/#/workspace?team-id=…&file-id=…&page-id=…`; `projectId` (the bot's Drafts) is only kept as a
record. Every Penpot MCP call runs in that tab, so the BA draws in that file, on that page. The platform has no
Penpot file per project: all projects that pick Penpot share this one.

To use another file:

1. Log in to http://localhost:9001 as the bot, create or open the file, go to the page the BA should draw on.
2. Copy `team-id`, `file-id` and `page-id` from the address bar into `target.json`.
3. Restart the bridge (it reads `target.json` only when it starts) and check its log shows `mcp status: connected`.

## Start / stop

```bash
docker compose -p penpot up -d          # restarts by itself after a reboot
cd bridge && npm install && set -a && . ../.env && set +a && node bridge.mjs   # must be restarted after a reboot
docker compose -p penpot down           # keeps data (named volumes penpot_postgres_v15, penpot_assets)
```
