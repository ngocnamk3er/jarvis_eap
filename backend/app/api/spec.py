"""Spec view: the project specification kept in the repository under docs/spec (Markdown, Mermaid, draw.io).

Shown at the default branch, or at the branch of an open merge request, so a spec change can be read before merge."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from app.api.workspace import _load_project
from app.services.code_host import CodeHostError, code_host_for

router = APIRouter(prefix="/api/projects/{project_id}/spec", tags=["spec"])

SPEC_DIR = "docs/spec"
MAX_FILE = 400_000


def _host(project_id: str):
    try:
        return code_host_for(_load_project(project_id))
    except CodeHostError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("")
async def spec_tree(project_id: str, ref: str = "") -> dict[str, Any]:
    host = _host(project_id)
    ref = ref or host.default_branch
    refs: list[dict[str, Any]] = [{"name": host.default_branch, "label": host.default_branch, "iid": None}]
    try:
        for mr in await host.list_mrs("opened"):
            refs.append({"name": mr.source_branch, "label": f"!{mr.iid} {mr.source_branch}", "iid": mr.iid})
        files = await host.list_files(SPEC_DIR, ref)
    except CodeHostError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ref": ref, "refs": refs, "dir": SPEC_DIR, "files": files}


@router.get("/file")
async def spec_file(project_id: str, path: str, ref: str = "") -> dict[str, Any]:
    if not path.startswith(SPEC_DIR + "/") or ".." in path.split("/"):
        raise HTTPException(status_code=400, detail=f"Only files under {SPEC_DIR}/ are shown here")
    host = _host(project_id)
    try:
        content = await host.read_file(path, ref or host.default_branch, limit=MAX_FILE)
    except CodeHostError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"path": path, "ref": ref or host.default_branch, "content": content}
