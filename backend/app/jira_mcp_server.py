"""The mock Jira MCP server on its own (app/api/mock_jira_mcp.py), apart from the platform's backend, so restarting
or redeploying the backend does not cut agents off from Jira in the middle of a run. It reads and writes the same
Postgres tables as the platform's Jira board.

Run: uvicorn app.jira_mcp_server:app --host 127.0.0.1 --port 8011 (settings.jira_mcp_url points the agents at it).
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import mock_jira_mcp
from app.db import close_pool


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield  # the platform's backend makes the schema; this server only uses it
    close_pool()


app = FastAPI(title="Mock Jira MCP", version="0.1.0", lifespan=lifespan)
app.include_router(mock_jira_mcp.router)


@app.get("/health")
def health():
    return {"status": "ok"}
