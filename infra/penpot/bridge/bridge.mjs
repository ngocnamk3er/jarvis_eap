// Penpot MCP bridge for jarvis-platform-mvp.
//
// Penpot's MCP server does not touch files itself: it forwards each tool call over a WebSocket to the "MCP plugin"
// running inside an open Penpot workspace tab. This process keeps one such tab open (headless Chromium, logged in
// as the BA bot account) so the BA agent's Penpot MCP calls always have a live session.
//
// Run: set -a; . ../.env; set +a; node bridge.mjs
// Needs PENPOT_BOT_EMAIL / PENPOT_BOT_PASSWORD (from ../.env) and target.json (the design file to keep open).
import { chromium } from 'playwright-core';
import fs from 'node:fs';

const PENPOT = process.env.PENPOT_URL || 'http://localhost:9001';
const CHROME = process.env.CHROME_PATH ||
  `${process.env.HOME}/.cache/ms-playwright/chromium-1228/chrome-linux64/chrome`;
const target = JSON.parse(fs.readFileSync(new URL('./target.json', import.meta.url)));
const workspaceUrl = `${PENPOT}/#/workspace?team-id=${target.teamId}&file-id=${target.fileId}&page-id=${target.pageId}`;

const log = (...a) => console.log(new Date().toISOString(), ...a);
let status = 'starting';
let statusSince = Date.now();

const browser = await chromium.launch({ executablePath: CHROME, headless: true });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });

async function login() {
  const r = await ctx.request.post(`${PENPOT}/api/rpc/command/login-with-password`, {
    data: { email: process.env.PENPOT_BOT_EMAIL, password: process.env.PENPOT_BOT_PASSWORD },
  });
  if (!r.ok()) throw new Error(`login failed: HTTP ${r.status()}`);
}

let page;
async function open() {
  if (page && !page.isClosed()) await page.close().catch(() => {});
  page = await ctx.newPage();
  page.on('dialog', d => d.dismiss());
  page.on('console', m => {
    const s = /MCP STATUS", status="([a-z-]+)"/.exec(m.text());
    if (s && s[1] !== status) {
      status = s[1];
      statusSince = Date.now();
      log('mcp status:', status);
    }
  });
  page.on('crash', () => { status = 'crashed'; statusSince = Date.now(); log('page crashed'); });
  status = 'loading';
  statusSince = Date.now();
  await page.goto(workspaceUrl, { waitUntil: 'domcontentloaded', timeout: 60000 });
}

async function ensure() {
  // The workspace redirects to the login page when the session expired.
  if (page && !page.isClosed() && page.url().includes('/auth/login')) {
    log('session expired, logging in again');
    await login();
    await open();
    return;
  }
  const stuck = status !== 'connected' && Date.now() - statusSince > 45000;
  if (!page || page.isClosed() || status === 'crashed' || stuck) {
    log(`reopening the workspace (status=${status})`);
    await open();
  }
}

await login();
await open();
log('bridge up:', workspaceUrl);

const timer = setInterval(() => ensure().catch(e => log('ensure failed:', e.message)), 15000);
for (const sig of ['SIGINT', 'SIGTERM']) {
  process.on(sig, async () => {
    clearInterval(timer);
    await browser.close().catch(() => {});
    process.exit(0);
  });
}
