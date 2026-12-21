"""Deployments view: what each environment runs, and the latest Jenkins CI / release builds."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.api.workspace import _load_project
from app.services import deploy

router = APIRouter(prefix="/api/projects/{project_id}/deploy", tags=["deploy"])


@router.get("")
async def deploy_status(project_id: str) -> dict[str, Any]:
    return await deploy.status(_load_project(project_id))
