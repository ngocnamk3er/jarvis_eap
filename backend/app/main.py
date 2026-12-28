from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import agents, code, deploy, projects, servers, spec, workspace
from app.config import settings
from app.db import close_pool, init_db
from app.services import agent_graph, builder, docker_cd, mr_ci, orchestrator


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    builder.fail_unfinished()
    orchestrator.recover()
    watcher = asyncio.create_task(mr_ci.watch()) if settings.mr_watch_seconds > 0 else None
    deployer = asyncio.create_task(docker_cd.watch()) if settings.docker_cd_seconds > 0 else None
    conductor = asyncio.create_task(orchestrator.watch()) if settings.orchestrator_seconds > 0 else None
    yield
    for task in (watcher, deployer, conductor):
        if task:
            task.cancel()
    await agent_graph.close_checkpointer()
    close_pool()


app = FastAPI(
    title="Jarvis Engineering Platform MVP",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(projects.router)
app.include_router(servers.router)
app.include_router(agents.router)
app.include_router(workspace.router)
app.include_router(code.router)
app.include_router(deploy.router)
app.include_router(spec.router)


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "llm_configured": bool(settings.llm_api_key.strip()),
        "llm_model": settings.llm_default_model,
    }


@app.get("/api/screenshots/{name}")
def screenshot(name: str):
    """Screenshots agents took through MCP tools (e.g. Playwright), for the thread view."""
    import re

    from fastapi import HTTPException
    from fastapi.responses import FileResponse

    from app.services.agent_runner import screenshots_dir

    if not re.fullmatch(r"[0-9a-f]{16}\.(png|jpg|webp)", name):
        raise HTTPException(status_code=404)
    path = screenshots_dir() / name
    if not path.exists():
        raise HTTPException(status_code=404)
    return FileResponse(path)
