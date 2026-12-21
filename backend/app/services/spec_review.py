"""Tech Lead approval of specification changes.

A merge request that changes anything under docs/spec/ can be merged only after a member with the TECH_LEAD role has
approved it at its current head commit. A later push makes the approval stale, so the Tech Lead approves what is merged.
The approval is a person's: agents (the REVIEWER's mr_review included) cannot give it.
In gitlab mode the merge happens in GitLab, so there the rule is GitLab's (CODEOWNERS + code owner approval);
the platform still shows the state.
"""
from __future__ import annotations

from typing import Any

from app.db import get_conn, now_iso
from app.services.code_host import MergeRequest

SPEC_DIR = "docs/spec/"
TECH_LEAD = "TECH_LEAD"


def spec_files(paths: list[str]) -> list[str]:
    return [p for p in paths if p.startswith(SPEC_DIR)]


def tech_leads(project_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id, name FROM members WHERE project_id = ? AND role = ? ORDER BY name", (project_id, TECH_LEAD))]


def _approval(project_id: str, iid: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM spec_approvals WHERE project_id = ? AND iid = ?", (project_id, iid)).fetchone()
    return dict(row) if row else None


async def status(project_id: str, host: Any, mr: MergeRequest) -> dict[str, Any]:
    """The spec_* fields of a merge request."""
    files = spec_files(await host.changed_files(mr.iid)) if mr.state == "opened" else []
    appr = _approval(project_id, mr.iid)
    return {
        "spec_files": files,
        "spec_reviewers": [m["name"] for m in tech_leads(project_id)],
        "spec_approved_by": appr["member_name"] if appr else "",
        "spec_approved_sha": appr["sha"] if appr else "",
        "spec_approval_current": bool(appr and mr.sha and appr["sha"] == mr.sha),
    }


def merge_block(mr: MergeRequest, st: dict[str, Any]) -> str:
    """Why this MR cannot be merged yet because of its spec changes ("" when it can)."""
    if not st["spec_files"] or st["spec_approval_current"]:
        return ""
    who = ", ".join(st["spec_reviewers"]) or "a Tech Lead (no member has the TECH_LEAD role yet)"
    files = ", ".join(f.removeprefix(SPEC_DIR) for f in st["spec_files"][:6])
    more = f" and {len(st['spec_files']) - 6} more" if len(st["spec_files"]) > 6 else ""
    if st["spec_approved_by"]:
        return (f"MR !{mr.iid} changes docs/spec ({files}{more}). {st['spec_approved_by']} approved an earlier version "
                f"({st['spec_approved_sha'][:10]}); the head is now {mr.sha[:10]}, so it needs the Tech Lead's "
                f"approval again ({who}).")
    return f"MR !{mr.iid} changes docs/spec ({files}{more}): it needs the Tech Lead's approval first ({who})."


def approve(project_id: str, mr: MergeRequest, member: dict[str, Any]) -> None:
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO spec_approvals (project_id, iid, sha, member_id, member_name, created_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT (project_id, iid) DO UPDATE SET sha = excluded.sha, member_id = excluded.member_id,
                   member_name = excluded.member_name, created_at = excluded.created_at""",
            (project_id, mr.iid, mr.sha, member["id"], member["name"], now_iso()),
        )


def agent_line(st: dict[str, Any]) -> str:
    """One line for an agent reading the MR."""
    if not st["spec_files"]:
        return ""
    if st["spec_approval_current"]:
        return f"Spec: approved by {st['spec_approved_by']} (Tech Lead) at this head."
    who = ", ".join(st["spec_reviewers"]) or "the Tech Lead"
    return (f"Spec: changes {len(st['spec_files'])} file(s) under docs/spec; waiting for the Tech Lead's approval "
            f"({who}). Only a person gives it; a maintainer cannot merge before.")
