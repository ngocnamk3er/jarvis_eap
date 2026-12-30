from __future__ import annotations

import base64
import hashlib
import json
import re
import uuid
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx
from langchain_core.messages import BaseMessage, HumanMessage

from app.config import settings
from app.models import RoleType, ToolCallRecord
from app.services.code_host import CodeHostError, RestGitLab
from app.services.executor import run_command_on_server
from app.services.jira_client import Issue, JiraError, MockJira, RestJira
from app.services import live, penpot_svg, spec_tools
from app.services import deploy as deploy_svc
from app.services.deploy import describe_pipeline, qa_env, rollout_by
from app.services.mcp_client import call_mcp_tool, call_mcp_tool_full, mcp_session_scope
from app.services.project_setup import in_scope
from app.services.agent_graph import run_graph_turn, thread_id_for

ROLE_MENTION_MAP: dict[str, RoleType] = {
    "@po": "PO",
    "@pm": "PM",
    "@ba": "BA",
    "@dev": "DEV",
    "@reviewer": "REVIEWER",
    "@review": "REVIEWER",
    "@tester": "TESTER",
    "@qa": "TESTER",
    "@devops": "DEVOPS",
    "@ops": "DEVOPS",
    "@pentest": "PENTEST",
    "@security": "PENTEST",
}


def detect_target_role(message: str, default_role: RoleType) -> tuple[RoleType, bool]:
    lowered = message.lower()
    for mention, role in ROLE_MENTION_MAP.items():
        if re.search(rf"(^|\s){re.escape(mention)}(\b|$)", lowered):
            return role, True
    return default_role, False


def choose_server_for_role(
    role: RoleType,
    is_handoff: bool,
    requested_server_id: str | None,
    agent_default_server_id: str | None,
    all_servers: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """The sandbox the agent works in: its own, or (when a human asks the agent directly) the one they picked.
    Only sandboxes are ever chosen: agents run nowhere else. Handed-over work runs in the receiving agent's own."""
    by_id = {s["id"]: s for s in all_servers if s["exec_mode"] == "sandbox"}
    if requested_server_id in by_id and not is_handoff:
        return by_id[requested_server_id]
    return by_id.get(agent_default_server_id or "")


def needs_approval(role: str, server: dict[str, Any] | None) -> bool:
    """Work an agent starts on its own (handoff, delegation) waits for a human when it is DevOps work (releases)."""
    return role == "DEVOPS"


ROLES: tuple[str, ...] = ("PO", "PM", "BA", "DEV", "REVIEWER", "TESTER", "DEVOPS", "PENTEST")
NO_SHELL_ROLES = {"REVIEWER"}  # reviews through the code host's diff and file APIs, never touches a server
CODE_TOOLS_BY_ROLE: dict[str, list[str]] = {
    "DEV": ["mr_create", "mr_list", "mr_get", "mr_comment"],
    "DEVOPS": ["mr_create", "mr_list", "mr_get", "mr_comment"],
    "BA": ["mr_create", "mr_list", "mr_get", "mr_comment"],  # spec changes go through a merge request too
    "REVIEWER": ["mr_list", "mr_get", "mr_diff", "repo_read_file", "mr_comment", "mr_review"],
}
DEFAULT_CODE_TOOLS = ["mr_list", "mr_get"]


def code_tools_for(role: str) -> list[str]:
    return CODE_TOOLS_BY_ROLE.get(role, DEFAULT_CODE_TOOLS)
MAX_DELEGATIONS_PER_TURN = 3
ORCHESTRATOR = "ORCHESTRATOR"
WAIT_EVENTS = ("ci", "merge", "deploy", "human")
MAX_TOOL_ROUNDS = 24  # model calls per agent turn; implementing + testing a ticket takes 10+, fixing CI more
LAST_ROUNDS_WARNING = 4  # the agent is told this many rounds before the limit, so it reports and hands off

DelegateFn = Callable[[str, str, str], Awaitable[tuple[bool, str, str]]]


@dataclass
class TurnContext:
    """Everything one agent turn may act on: the project's Jira, one server, the agent's MCPs.

    mode: "ticket" (an agent working an issue thread; may hand off),
          "project" (a role agent tagged directly in the project thread),
          "orchestrator" (the PM coordinating from the project thread; delegates, no shell),
          "conductor" (the ticket's ORCHESTRATOR agent: delegates the ticket's work, then waits for an event).
    """

    jira: MockJira | RestJira | None
    jira_key: str
    server: dict[str, Any] | None
    enabled_mcps: list[dict[str, Any]] = field(default_factory=list)
    author: str = "Jarvis agent"
    role: str = ""
    mode: str = "ticket"
    handoff: dict[str, str] | None = None  # set by the handoff tool, acted on after the turn
    deploy: dict[str, Any] | None = None  # the project's deploy pipeline (Jenkins + ArgoCD), if any
    human_request: str = ""  # the human's own message when a human started this turn directly
    delegate: DelegateFn | None = None
    delegations: int = 0
    code: RestGitLab | None = None
    issue_key: str = ""  # the ticket this thread is about, if any
    git_env: dict[str, str] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)  # e.g. MR reviews, reported in the thread after the turn
    images: list[dict[str, str]] = field(default_factory=list)  # screenshots waiting to be shown to the model
    last_images: list[str] = field(default_factory=list)  # URLs of the last tool call's screenshots, for the UI
    project_id: str = ""
    thread_key: str = ""  # with project_id and role, names this role's checkpointed conversation in the thread
    asked_msg_id: str | None = None  # the thread message this turn answers (given as user_message, not history)
    target_url: str = ""  # product verification: the product under test
    scope: list[str] = field(default_factory=list)  # product verification: the only hosts agents may reach
    agents: list[str] = field(default_factory=list)  # conductor: the roles that have an agent in this project
    reads: dict[str, str] = field(default_factory=dict)  # mr_diff / repo_read_file this turn: content hash -> summary
    thinking: str = ""  # the model's thinking during the turn, saved with the agent's message


THINKING_LIMIT = 20_000  # characters of a turn's thinking saved with its message (the end: it led to the answer)


def keep_thinking(thinking: str) -> str:
    if len(thinking) <= THINKING_LIMIT:
        return thinking
    return f"[first {len(thinking) - THINKING_LIMIT} characters of thinking not kept]\n" + thinking[-THINKING_LIMIT:]


URL_RE = re.compile(r"\b(?:https?|wss?|ftp)://[^\s'\"<>()]+", re.I)


def out_of_scope(ctx: TurnContext, *texts: str) -> list[str]:
    """URLs in a command or tool arguments that point outside the project's scope (product verification only).

    A guard for honest mistakes, not a boundary: a command can reach a host without writing its URL. The boundary
    is the sandbox's egress policy."""
    if not ctx.scope:
        return []
    return [u for t in texts for u in URL_RE.findall(t) if not in_scope(u, ctx.scope)]


def _issue_text(issue: Issue) -> str:
    lines = [
        f"{issue.key} [{issue.status}] {issue.summary}",
        f"Type: {issue.issue_type or '-'} · Priority: {issue.priority or '-'} · Assignee: {issue.assignee or '-'}",
        "",
        issue.description or "(no description)",
    ]
    if issue.comments:
        lines += ["", "Recent comments:"] + [f"- {c['author']}: {c['body']}" for c in issue.comments]
    return "\n".join(lines)


def _spec(name: str, description: str, props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "description": description,
                                             "parameters": {"type": "object", "properties": props, "required": required}}}


# The ticket orchestrator's own tools (mode "conductor"): it gives work to role agents and sleeps between events.
CONDUCTOR_TOOLS = [
    _spec("delegate",
          "Give this ticket's next piece of work to one role agent. It works in the ticket's thread (its sandbox, its "
          "tools) and its report comes back to you as the result. One role at a time; at most 3 per turn.",
          {"role": {"type": "string", "enum": ["BA", "DEV", "REVIEWER", "TESTER", "PO", "PM"]},
           "objective": {"type": "string", "description": "What done looks like for this task."},
           "output": {"type": "string", "description": "What the agent must report back."},
           "boundaries": {"type": "string", "description": "What it must not do."}},
          ["role", "objective", "output", "boundaries"]),
    _spec("wait_for",
          "Sleep until an event, then you are woken with what happened. ci: the CI result of merge request mr_iid at "
          "its current head. merge: a person merges (or closes) mr_iid. deploy: environment runs version (the "
          "7-letter commit). human: a person answers your question in the thread. After calling it, end your turn.",
          {"event": {"type": "string", "enum": list(WAIT_EVENTS)},
           "mr_iid": {"type": "integer", "description": "For ci and merge."},
           "environment": {"type": "string", "description": "For deploy, e.g. dev."},
           "version": {"type": "string", "description": "For deploy: the 7-letter commit it must run."},
           "question": {"type": "string", "description": "For human: what you need, in one or two sentences."}},
          ["event"]),
    _spec("finish",
          "End the orchestration of this ticket: done (verified as the ticket asks) or blocked (it cannot go on "
          "without a decision you cannot take). After calling it, end your turn.",
          {"outcome": {"type": "string", "enum": ["done", "blocked"]},
           "summary": {"type": "string", "description": "What was delivered and verified, or what blocks it."}},
          ["outcome", "summary"]),
]


def _openai_tool_specs(enabled_mcps: list[dict[str, Any]], jira_key: str = "", mode: str = "ticket",
                       role: str = "", has_code: bool = True,
                       deploy: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    unlisted = [m for m in enabled_mcps if not m.get("tool_schemas")]
    mcp_names = ", ".join(m["name"] for m in unlisted) or "none"

    def fn(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": {"type": "object", "properties": properties, "required": required},
            },
        }

    bash = fn(
        "bash",
        "Run a bash command on the active server, in its workspace directory. "
        "This is the only way to act on the server: git, pytest, docker compose, kubectl, psql, curl, "
        "and reading or writing files (cat, ls, heredoc) all go through it.",
        {"command": {"type": "string"}},
        ["command"],
    )
    handoff = fn(
        "handoff",
        "Hand this ticket to the next role once your part is done (e.g. DEV -> TESTER after the code is in). "
        "The next agent starts from your summary, so say what you did, where, and what they must check. "
        "Work for DEVOPS (staging/production) waits for a human to approve.",
        {
            "role": {"type": "string", "enum": list(ROLES)},
            "summary": {"type": "string", "description": "What you did, where, and what the next role should do."},
        },
        ["role", "summary"],
    )
    delegate = fn(
        "delegate",
        "Give one ticket's work to a role agent. It works in that ticket's thread and its reply comes back to you. "
        "One delegation per ticket per turn; at most 3 per turn. Work for DEVOPS waits for human approval.",
        {
            "role": {"type": "string", "enum": [r for r in ROLES if r != "PM"]},
            "issue_key": {"type": "string"},
            "objective": {"type": "string", "description": "What done looks like for this task."},
            "output": {"type": "string", "description": "What the agent must report back, e.g. files changed + test result."},
            "boundaries": {"type": "string", "description": "What it must not do, e.g. do not touch other tickets' files."},
        },
        ["role", "issue_key", "objective", "output", "boundaries"],
    )
    # MCP servers whose tools/list is known appear as one function per allowed tool, with the server's own
    # input schema (as MCP hosts do). call_mcp_tool remains only for servers never discovered.
    mcp_fns = mcp_function_specs(enabled_mcps)
    generic = [] if not unlisted else [fn(
        "call_mcp_tool",
        f"Call a tool on one of this agent's enabled MCP servers ({mcp_names}).",
        {
            "mcp_name": {"type": "string"},
            "tool_name": {"type": "string"},
            "arguments": {"type": "object"},
        },
        ["mcp_name", "tool_name"],
    )]
    mcp = [*mcp_fns, *generic]
    if any(mcp_slug(m) == "penpot" for m in enabled_mcps):
        mcp.append(fn(
            "penpot_draw_svg",
            "Draw one screen in Penpot from SVG: a new board named `board`, to the right of the other boards, the "
            "size of the SVG. rect, circle and ellipse become Penpot shapes; text becomes editable Penpot text (the "
            "default font, Source Sans Pro); <g id=...> becomes a named group; path, line, polygon, polyline, image "
            "and gradients are imported as paths. Each element's id becomes its layer name, so give every element "
            "an id saying what it is (input-amount, button-save, row-expense). Write plain attributes (x, y, width, "
            "height, rx, fill, stroke, stroke-width, font-size, font-weight, text-anchor) and translate() only; use "
            "one <tspan dy=...> per extra line of a text. Returns the board's id and what could not be drawn.",
            {"board": {"type": "string", "description": "The board's name: '<ISSUE-KEY> <screen>'."},
             "svg": {"type": "string", "description": "The whole screen as one <svg> with width and height."}},
            ["board", "svg"],
        ))
    iid = {"iid": {"type": "integer", "description": "The MR number, e.g. 3 for !3."}}
    code_specs = {
        "mr_create": fn(
            "mr_create",
            "Open a merge request from a branch you already pushed (git push -u origin <branch>) into the default "
            "branch. CI starts on it. Returns the MR, or the open one for that branch if it exists.",
            {"source_branch": {"type": "string"}, "title": {"type": "string"},
             "description": {"type": "string", "description": "What changed, why, and how it was tested."}},
            ["source_branch", "title", "description"],
        ),
        "mr_list": fn("mr_list", "List merge requests with their CI and review state.",
                      {"state": {"type": "string", "enum": ["opened", "merged", "all"]}}, []),
        "mr_get": fn("mr_get", "Read one merge request: branches, CI result (with the end of the CI log), reviews and comments.",
                     iid, ["iid"]),
        "mr_diff": fn("mr_diff", "Read the changes of a merge request as a unified diff.", iid, ["iid"]),
        "repo_read_file": fn(
            "repo_read_file", "Read a file from the repository at a branch or commit (default: the default branch).",
            {"path": {"type": "string"}, "ref": {"type": "string"}}, ["path"],
        ),
        "mr_comment": fn("mr_comment", "Comment on a merge request.",
                         {**iid, "body": {"type": "string"}}, ["iid", "body"]),
        "mr_review": fn(
            "mr_review",
            "Give your review verdict on a merge request: approve, or request_changes with numbered, concrete fixes. "
            "Approving does not merge; a human maintainer merges.",
            {**iid, "verdict": {"type": "string", "enum": ["approve", "request_changes"]}, "body": {"type": "string"}},
            ["iid", "verdict", "body"],
        ),
    }
    names = ["mr_list", "mr_get"] if mode in ("orchestrator", "conductor") else code_tools_for(role)
    code = [code_specs[n] for n in names] if has_code else []
    shell = [] if role in NO_SHELL_ROLES else [bash]
    ops: list[dict[str, Any]] = []
    if role == "DEVOPS" and deploy:
        ops = [
            fn("deploy_status", "What each environment runs (from its /health), what Git asks it to run, which "
               "version waits to be released to it, and whether a protected one has an approval.", {}, []),
            fn("release", "Release one environment: the version of the environment it is released from goes to it "
               "through the project's Jenkins release job (a commit to the GitOps repository; "
               f"{rollout_by(deploy)} rolls it out). "
               "One release per turn. A protected environment needs a person's approval for that exact version.",
               {"environment": {"type": "string", "enum": deploy_svc.releasable(deploy) or [""]}}, ["environment"]),
        ]
    if mode == "orchestrator":
        return [*code, delegate, *mcp]
    if mode == "conductor":
        status = [] if not deploy else [fn(
            "deploy_status", "What each environment runs (from its /health), what Git asks it to run, and the latest "
            "builds with the end of a failed one's log.", {}, [])]
        return [*code, *status, *CONDUCTOR_TOOLS, *mcp]
    if mode == "project":
        return [*shell, *code, *ops, *mcp]
    return [*shell, *code, *ops, handoff, *mcp]


# origin, then the current branch (also when it has no commit yet: a clone of an empty repository), or the
# commit when HEAD is detached
REPO_CHECK = ("git rev-parse --is-inside-work-tree >/dev/null 2>&1 && git remote get-url origin "
              "&& { git symbolic-ref --short -q HEAD || git rev-parse --short HEAD; } "
              "&& { git log -1 --format=%cI 2>/dev/null || echo -; }")  # the date of the commit checked out


def _without_userinfo(url: str) -> str:
    return re.sub(r"://[^/@\s]+@", "://", url)


async def repo_note(ctx: TurnContext) -> str:
    """What the agent's workspace holds, looked at now rather than assumed: the clone (origin, current branch) and
    the rules for working with it, or that there is no clone yet and the human has to set it up."""
    if not (ctx.code and ctx.server) or ctx.role in NO_SHELL_ROLES:
        return ""
    try:
        res = await run_command_on_server(ctx.server, REPO_CHECK, timeout_seconds=20, extra_env=ctx.git_env)
        code, out, err = res.exit_code, res.stdout.split(), (res.stderr or "").strip()
    except Exception as exc:  # noqa: BLE001 - the turn goes on; the agent is told what is known
        code, out, err = 1, [], f"{type(exc).__name__}: {exc}"
    root = ctx.server.get("work_dir") or "."
    if code != 0 or len(out) < 2:
        reason = err.splitlines()[-1][:200] if err else "it is not a git repository"
        return (f"Repository: the workspace ({root}) does not hold a clone of the project repository yet ({reason}). "
                "Do not clone it or set up git credentials yourself: tell the human to press Code → Set up, and "
                "do the parts of the task that need no code until then.\n")
    origin, branch = _without_userinfo(out[0]), out[1]
    dated = f" (its last commit is from {out[2]})" if len(out) > 2 and out[2] != "-" else ""
    where = f" ({ctx.code.web_url})" if getattr(ctx.code, "web_url", "") else ""
    main = ctx.code.default_branch
    return (
        f"Repository: the workspace root {root} is already a clone of the project repository{where}: origin "
        f"{origin}, now on branch {branch}{dated}, default branch {main}. Nobody updates this clone for you: "
        "others merge to it between your turns. Start with `git fetch --prune origin`; on "
        f"{main} with no changes of your own, `git pull --ff-only` before you read files; on another branch, "
        f"`git log --oneline HEAD..origin/{main}` shows what you lack. A branch a human deleted on GitLab (when "
        f"merging its MR) is gone from origin after that fetch: do not reuse it (git pull on it fails), start a new "
        f"branch from origin/{main}. "
        "Your sandbox and its clone are yours alone: the other agents (BA, DEV, TESTER...) each work in a sandbox "
        "of their own and cannot see your files, branches or ports (only a human can open a port of yours, through "
        "Servers → Preview). They see only what you push to GitLab, write in Jira, or say in the thread. Commit and "
        "push before you hand off, and point to branches, commits and MRs (with their GitLab links), never to paths "
        "or ports in your sandbox. git is set up to fetch and "
        "to push branches with the project's credentials: do not configure credentials, and never read, print or "
        "copy ~/.git-credentials or any token. Work on merge requests only through the mr_* tools, not by calling "
        "the code host's API (curl) yourself. For links in Jira or in your reply, use the URLs mr_create and mr_get "
        "return: the origin address may be one only the workspace can reach.\n"
    )


def conductor_prompt(project: dict[str, Any], issue: Issue, ctx: TurnContext) -> str:
    """The ticket orchestrator: runs one ticket from spec to verified, by delegating and waiting for events."""
    lines = [
        f"You are the Orchestrator of ticket {issue.key} in project {project['name']}. You run this ticket from "
        "spec to verified by giving work to the project's role agents with `delegate`, and by sleeping with "
        "`wait_for` until something happens (CI, a merge, a deploy, a person's answer). You never write specs, "
        "code or tests yourself, and you have no shell.",
        f"Role agents in this project: {', '.join(ctx.agents) or 'none'}.",
        "The ticket as it is in Jira now:\n" + _issue_text(issue),
        "",
        "The usual flow (skip a step whose agent the project does not have, and say so):",
        "1. BA writes or updates the spec (docs/spec/) for this ticket on the ticket's branch and pushes it; it does "
        "not open the merge request.",
        "2. DEV implements it on the same branch, runs the tests, pushes, and opens one merge request (spec and "
        "code together). Ask it for the MR number.",
        "3. wait_for ci on that MR. Failed: delegate DEV with the failure (mr_get shows the end of the CI log), "
        "then wait_for ci again.",
        "4. CI green: REVIEWER reviews the MR. Changes requested: DEV fixes them on the same branch, then CI and "
        "REVIEWER again. Trust mr_get, not the report: the review counts only when mr_get shows 'approved by' or "
        "'changes requested'. If it shows 'not reviewed', delegate REVIEWER again to give its verdict with mr_review.",
        "5. Approved (mr_get) and green: wait_for merge. Only a person merges; you cannot and must not ask an agent to.",
    ]
    cfg = ctx.deploy or {}
    auto = [e for e in cfg.get("envs", []) if e.get("auto_deploy")]
    if auto:
        env = auto[0]
        lines += [
            f"6. After the merge, CI tests, builds and deploys main to {env['name']} ({env['url']}). wait_for deploy "
            f"with environment {env['name']} and the merge commit you are told when woken. If that build fails, "
            "DEV fixes it on a new branch from main with a new MR (back to step 3).",
            f"7. TESTER verifies the ticket's acceptance criteria on {env['url']} (tell it this URL; it is where the "
            "merged version runs). Failed: DEV fixes it on a new branch and MR, then the flow repeats from step 3.",
            "8. Passed: finish with outcome done; if TESTER could not verify some criteria (e.g. no browser), say "
            "which in the summary. Releasing to further environments is a person's call, not yours.",
        ]
    else:
        lines += ["6. The project has no deployments: after the merge, TESTER verifies the acceptance criteria from "
                  "the merged code; then finish with outcome done."]
    lines += [
        "",
        "Rules:",
        "- One delegation at a time, and only for this ticket. Each one says the objective, what to report back "
        "(branch, MR number, files, test results) and the boundaries.",
        "- Check facts yourself with mr_get / mr_list" + (" / deploy_status" if cfg else "") + " instead of "
        "trusting a report.",
        "- Every turn ends with exactly one of: wait_for (something will happen) or finish. Then end the turn with "
        "a 1-3 line status for the people reading the thread.",
        "- When the same step fails three times, an agent cannot go on, or the ticket needs a product decision: "
        "wait_for human with a precise question. A person answering in the thread wakes you.",
        "- Your messages are short reports for people: what happened, what you asked for, what you wait for. Do not "
        "think aloud in them.",
    ]
    return "\n".join(lines)


def ci_test_note(deploy: dict[str, Any] | None) -> str:
    """For DEV: where and how CI runs the tests, so a test does not lean on what only the sandbox has."""
    test = ((deploy or {}).get("pipeline") or {}).get("ctx") or {}
    cmd = test.get("test_command") or ""
    if not cmd or cmd == "true":
        return ""
    return (
        f"CI tests each MR head in a fresh `{test.get('test_image') or 'python:3.13-slim'}` container, as a user "
        f"without root, with: `{cmd}`. It has only what that command installs, not what your sandbox has: a test "
        "that imports anything else fails in CI though it passes for you."
        + (" Put every package the app or its tests need in requirements.txt." if "requirements.txt" in cmd else
           " Use only the standard library and what that command installs.")
        + " Run the same command in your sandbox before you push.\n"
    )


def spec_flow(role: str, branch_hint: str, ctx: TurnContext) -> str:
    """How a role uses the project specification in the repository (docs/spec)."""
    slugs = {mcp_slug(m) for m in ctx.enabled_mcps}
    main = ctx.code.default_branch if ctx.code else "main"
    text = (
        "Specification: docs/spec/ in the repository is the project's specification and the source of truth for "
        "behaviour (docs/spec/README.md is the index; rules have IDs such as R-REF-3). Read the parts the ticket "
        "touches before you work: `ls docs/spec` first and read only files that are there. A project whose first "
        "spec is not written (or not merged) yet has no docs/spec: then there is no spec yet, go on without it. "
        "When the ticket and the spec disagree, or two parts of the spec do, point it out "
        "and ask a human to decide; do not settle it yourself. Spec and code are merged together by a person, "
        "who reads both in the merge request.\n"
    )
    if role == "BA":
        text += (
            "You keep docs/spec up to date for each story, in the repository: on the ticket's branch (git fetch "
            f"origin && git checkout -B {branch_hint} origin/{main}, or the ticket's branch if it already exists), "
            "edit the Markdown in docs/spec/ (rules with IDs, acceptance criteria, API, UI), list each spec file in "
            "docs/spec/README.md (create it, and docs/spec/changelog.md, when they are missing), add a line to "
            "docs/spec/changelog.md, commit and `git push -u origin <branch>`. DEV continues on the same branch, so "
            "spec and code reach main together in one merge request, which DEV opens when the code is ready: when the "
            "ticket needs code, do not open it yourself, hand off to DEV. Only for a change that is spec alone, open "
            "the merge request yourself with mr_create. Put the branch name and the spec files you changed in the "
            "Jira ticket.\n"
        )
        if spec_tools.MERMAID_SLUG in slugs:
            text += ("Diagrams in the text are ```mermaid blocks (flowchart, sequenceDiagram, stateDiagram-v2, "
                     "erDiagram). Check each one with mermaid__generate_mermaid_diagram: it returns the rendered image "
                     "or the syntax error with its line.\n")
        if spec_tools.DRAWIO_SLUG in slugs:
            text += ("A diagram that needs its own layout or icons (architecture, deployment, a large flow) is a "
                     ".drawio file under docs/spec/diagrams/: make it with draw_io__create_diagram (Mermaid in, or "
                     "draw.io XML; draw_io__search_shapes finds icon styles) and save_as=<that path>, then link it "
                     "from the Markdown like [Deployment](diagrams/deployment.drawio).\n")
    elif role == "DEV":
        text += ("If the BA pushed the ticket's branch with the spec change, continue on that branch and open the "
                 "merge request for both (title: what the ticket delivers, not only the spec); if one is already open "
                 "for that branch, push to it and set nothing up again. When your code changes documented behaviour, "
                 "update docs/spec on the same branch.\n")
    elif role == "REVIEWER":
        text += ("Review the code against docs/spec as well as the ticket (repo_read_file reads it at the MR branch): "
                 "behaviour that differs from the spec, or a behaviour change without the matching spec change, is a "
                 "reason to request changes.\n")
    elif role == "TESTER":
        text += "Test against the rules in docs/spec as well as the ticket's acceptance criteria.\n"
    return text


def ci_name(deploy: dict[str, Any], job: bool = False) -> str:
    """Who builds: the platform's own CI or Jenkins (with its job's name)."""
    if deploy.get("ci") == "builtin":
        return "the platform's own CI"
    return f"Jenkins job {deploy.get('ci_job', '')}" if job else "Jenkins"


def ci_check(deploy: dict[str, Any]) -> str:
    return "deploy_status (it lists the latest builds)" if deploy.get("ci") == "builtin" else "jenkins__getBuild"


def mcp_slug(mcp: dict[str, Any]) -> str:
    """'Jira MCP' -> 'jira', 'Jenkins MCP' -> 'jenkins': the prefix of that server's function names."""
    slug = re.sub(r"[^a-z0-9]+", "_", mcp["name"].lower()).strip("_")
    return re.sub(r"_?mcp$", "", slug) or "mcp"


def _mcp_tools(mcp: dict[str, Any]) -> list[dict[str, Any]]:
    allowed = mcp.get("allowed_tools") or []
    blocked = set(mcp.get("blocked_tools") or [])
    return [t for t in mcp.get("tool_schemas") or []
            if (not allowed or t["name"] in allowed) and t["name"] not in blocked]


# Penpot's MCP is driven by JavaScript against its plugin API, which models barely know: the agent needs Penpot's
# own guide and API pages whole. At the default limits it got 4000 of the guide's ~29 000 characters (nothing on
# text, layout or creating designs), cut API pages and a cut execute_code description, and guessed the API.
MCP_DESCRIPTION_LIMIT = 1000  # characters of an MCP tool's description sent to the model on every call
MCP_DESCRIPTION_LIMITS = {"penpot": 2000}  # per MCP slug: execute_code's description is ~1500 characters
MCP_OUTPUT_LIMITS = {"penpot__high_level_overview": 32_000, "penpot__penpot_api_info": 12_000}  # else 4000

# How to draw a wireframe with Penpot's execute_code, in the prompt of an agent that has the Penpot MCP. Each line was
# run on Penpot 2.18 (2026-12-29); it answers the errors agents made: shape.width = …, fills[0].fillColor = …,
# createText(""), fontWeight "500", lost references between calls, exploring penpot.currentUser and the selection.
# Ideas also from the community skills ar27111994/penpot-mcp and github/awesome-copilot penpot-uiux-design (MIT),
# where they matched what Penpot 2.18 does (some of their notes, e.g. on appendChild order, did not).
PENPOT_CHEAT_SHEET = """Penpot API facts (checked on this Penpot); follow them rather than exploring the API:
- New screens go through penpot_draw_svg. With execute_code, change one screen per call (about 10 shapes). Keep ids in `storage` under your ticket's key \
(storage["<ISSUE-KEY>"] = { listBoard: b.id }) and get shapes back with penpotUtils.findShapeById(id). Return small plain \
data (ids, names, sizes).
- `storage` is a plain object (no get or set) shared by every agent drawing in this Penpot, and it is emptied when \
Penpot reloads: use it within one turn only. In a later turn, find your boards by name ('<ISSUE-KEY> <screen>').
- New board to the right of the others: const x = penpot.root.children.filter(s => s.type === "board")\
.reduce((m, s) => Math.max(m, s.x + s.width + 100), 0); const b = penpot.createBoard(); b.name = "<ISSUE-KEY> Expenses"; \
b.resize(390, 844); b.x = x; b.y = 0. Mobile 390x844, desktop 1440x900.
- width and height are read-only: shape.resize(w, h). x and y are page coordinates and writable for any shape; to \
place a child relative to its board: b.appendChild(s); penpotUtils.setParentXY(s, 16, 96).
- Text: penpot.createText("Label") needs a non-empty string (with "" it returns null). Then t.fontSize = "16"; \
t.fontWeight = "600"; t.name = "label-total". The default font (Source Sans Pro) has weights 200, 300, 400, 600, \
700, 900 only: "500" fails. text.resize() makes growType "fixed": set t.growType = "auto-height" after it.
- Fills and strokes are replaced whole, never edited in place: s.fills = [{ fillColor: "#F3F4F6", fillOpacity: 1 }]; \
s.strokes = [{ strokeColor: "#D1D5DB", strokeOpacity: 1, strokeWidth: 1, strokeStyle: "solid", strokeAlignment: \
"inner" }]; s.borderRadius = 8. Colours are upper-case hex.
- Children stack in the order they are appended (last on top): append a row's background before its text. A list: \
const l = penpot.createBoard(); b.appendChild(l); const f = l.addFlexLayout(); f.dir = "column"; f.rowGap = 8; \
then l.appendChild(item) in reading order; await l.waitForLayoutUpdate() before reading positions.
- Name shapes by function (input-amount, button-save, row-expense). Do not read penpot.currentUser or the selection; \
they are not needed. When a call fails, read the error, change the code, and do not send the same code again.
"""


# Penpot's errors and what fixes them, appended to a failed call's output. Each message as Penpot 2.18 gives it
# (checked 2026-12-30). An unknown name reads as undefined in execute_code, not as a ReferenceError, so a variable
# kept from an earlier call shows up as "Cannot read properties of undefined".
PENPOT_ERROR_HINTS: list[tuple[re.Pattern[str], str]] = [(re.compile(p), h) for p, h in (
    (r"Font weight '[^']*' not supported",
     'fontWeight is a string, one of the weights the error lists: "400" regular, "600" semibold, "700" bold.'),
    (r"which has only a getter",
     "That property is read-only. Size: shape.resize(w, h). Into a board: board.appendChild(shape)."),
    (r"object is not extensible",
     "Penpot objects take no new properties: that name is not in the API (look it up with penpot__penpot_api_info). "
     'A border is a stroke: s.strokes = [{ strokeColor: "#D1D5DB", strokeOpacity: 1, strokeWidth: 1, '
     'strokeStyle: "solid", strokeAlignment: "inner" }].'),
    (r"Value not valid: :\w+\. Code: :appendChild",
     "Only boards and groups take children, not rectangles or texts. Append both to the board, the background "
     "first and the text after it (last appended is on top)."),
    (r"Code: :name\b", "name must be a non-empty string."),
    (r"Code: :createText", "penpot.createText(text) takes one non-empty string."),
    (r"properties of null",
     'Something is null: penpot.createText("") returns null (give it text), and penpotUtils.findShapeById returns '
     "null for an id Penpot no longer has (storage is emptied when Penpot reloads: find the board by name)."),
    (r"properties of undefined",
     "Something is undefined. Variables do not survive between execute_code calls: each call is a new function, "
     "and a name from an earlier call reads as undefined. Keep ids in storage[\"<ISSUE-KEY>\"] and get shapes back "
     "with penpotUtils.findShapeById(id), or find your board by name in penpot.root.children."),
    (r"storage\.\w+ is not a function",
     'storage is a plain object: storage["<ISSUE-KEY>"] = { listBoard: b.id }, then read storage["<ISSUE-KEY>"].'),
    (r"could not be cloned",
     "The code ran and its shapes exist; only its return value could not be sent back. Return plain data such as "
     "{ id: b.id, name: b.name }, and do not draw those shapes again: find them by name."),
    (r"Permission \S+ is not granted",
     "Users, teams and other files are not readable here, and drawing does not need them: work on penpot.root and "
     "your boards."),
    (r"No Penpot sessions are connected",
     "Penpot's bridge is not connected. Do not retry in a loop: tell the human the Penpot bridge must be running, "
     "and do the parts of the task that need no design."),
)]


def penpot_hint(output: str) -> str:
    """What fixes a failed Penpot call, for the model: a small model guesses this API, and the bare error rarely says
    what to do instead."""
    hints = [h for p, h in PENPOT_ERROR_HINTS if p.search(output)]
    m = None if hints else re.search(r"Value not valid.*?Code: :([\w-]+)", output)
    if m:
        hints.append(f"The value given to {m.group(1)} has the wrong type or format: look up {m.group(1)} with "
                     "penpot__penpot_api_info.")
    return "".join(f"\nHint: {h}" for h in hints)


async def _draw_svg(args: dict[str, Any], ctx: TurnContext) -> tuple[bool, str, str]:
    """penpot_draw_svg: the SVG is read and checked here, then drawn by one fixed script through execute_code
    (services/penpot_svg.py)."""
    match = next((m for m in ctx.enabled_mcps if mcp_slug(m) == "penpot"), None)
    if not match:
        return False, "Penpot not enabled", "This agent has no Penpot MCP server."
    if "execute_code" not in [t["name"] for t in _mcp_tools(match)]:
        return False, "Penpot drawing not allowed", "execute_code is not allowed on this agent's Penpot MCP server."
    board = re.sub(r"\s+", " ", str(args.get("board", ""))).strip()[:120] or "Screen"
    if ctx.issue_key and not board.upper().startswith(ctx.issue_key.upper()):
        board = f"{ctx.issue_key} {board}"
    try:
        drawing = penpot_svg.read_svg(str(args.get("svg", "")))
    except penpot_svg.SvgError as exc:
        return False, f"Penpot → {board}: SVG not drawn", f"Nothing was drawn. {exc}"
    res: dict[str, Any] = {}
    notes = list(drawing.notes)
    parts = penpot_svg.parts(drawing)
    for n, ops in enumerate(parts):
        ok, out, _ = await call_mcp_tool_full(
            match, "execute_code", {"code": penpot_svg.script(board, drawing, ops, res.get("board"))}, limit=None)
        try:
            part = json.loads(out)["result"] if ok and not out.startswith("Tool execution failed") else None
        except (ValueError, KeyError, TypeError):
            part = None
        if not isinstance(part, dict) or not part.get("board"):
            why = (part or {}).get("error") if isinstance(part, dict) else out[:1500]
            if not res:
                return False, f"Penpot → {board}: failed", f"Nothing was drawn: {why}{penpot_hint(str(why))}"
            notes.append(f"part {n + 1} of {len(parts)} was not drawn: {why}")
            break
        notes += part.get("notes", [])
        res = {**part, "layers": res.get("layers", 0) + part.get("layers", 0), "same": res.get("same", part["same"])}
    text = (f"Drew board '{res['name']}' ({res['width']:g}x{res['height']:g}, id {res['board']}) with "
            f"{res['layers']} layers named by their SVG ids; texts are editable, in Penpot's default font. "
            f"Check it with penpot__export_shape (shapeId {res['board']}).")
    if notes:
        text += "\nNot drawn as written:\n" + "\n".join(f"- {n}" for n in notes[:20])
    if res.get("same"):
        text += (f"\nOther boards already have this name ({', '.join(res['same'])}): this one is to the right of "
                 "them. Say in the ticket which is current.")
    return True, f"Penpot → draw {res['name']}" + (f" ({len(notes)} not drawn as written)" if notes else ""), text


def mcp_function_specs(enabled_mcps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    specs = []
    for m in enabled_mcps:
        limit = MCP_DESCRIPTION_LIMITS.get(mcp_slug(m), MCP_DESCRIPTION_LIMIT)
        for t in _mcp_tools(m):
            params = spec_tools.adapt_schema(mcp_slug(m), t)
            specs.append({"type": "function", "function": {
                "name": f"{mcp_slug(m)}__{t['name']}"[:64],
                "description": f"[{m['name']}] {t.get('description') or t['name']}"[:limit],
                "parameters": params if params.get("type") == "object" else {"type": "object", "properties": {}},
            }})
    return specs


async def _execute_tool(name: str, args: dict[str, Any], ctx: TurnContext) -> tuple[bool, str, str]:
    if name == "bash":
        server = ctx.server
        if ctx.role in NO_SHELL_ROLES:
            return False, "bash not available", (f"The {ctx.role} agent has no shell and never will in this turn; "
                                                 "use only the tools you were given (mr_*, repo_read_file).")
        if not server:
            return False, "No sandbox", "You have no sandbox, so you cannot run commands. Ask a human to give you one."
        cmd = str(args.get("command", ""))
        outside = out_of_scope(ctx, cmd)
        if outside:
            return False, "Out of scope", (f"Refused: {', '.join(outside[:3])} is outside this project's scope "
                                           f"({', '.join(ctx.scope)}). Only those hosts may be tested.")
        res = await run_command_on_server(server, cmd, extra_env=ctx.git_env)
        out = (res.stdout + ("\n" + res.stderr if res.stderr else "")).strip()
        if res.exit_code or not out:  # the model sees this, not the ok flag: a failure must show in the text
            out = f"{out}\n(exit {res.exit_code})".strip()
        return res.exit_code == 0, f"{server['name']}: $ {cmd}", out

    if name.startswith("jira_"):
        if not ctx.jira:
            return False, "Jira not connected", "This project has no working Jira connection. Set it up under Jira Connection."
        try:
            if name == "jira_search":
                jql = str(args.get("jql") or "")
                issues = await ctx.jira.search(jql, limit=30)
                out = "\n".join(f"{i.key} [{i.status}] {i.summary}" for i in issues) or "(no issues)"
                return True, f"Jira search {ctx.jira_key}" + (f": {jql}" if jql else ""), out
            key = str(args.get("key", "")).upper()
            if name == "jira_get_issue":
                return True, f"Jira read {key}", _issue_text(await ctx.jira.get(key))
            if name == "jira_comment":
                body = str(args.get("body", ""))
                await ctx.jira.comment(key, body, author=ctx.author)
                return True, f"Jira comment on {key}", body
            if name == "jira_transition":
                new_status = await ctx.jira.transition(key, str(args.get("status", "")))
                return True, f"Jira {key} → {new_status}", f"{key} is now {new_status}"
        except JiraError as exc:
            return False, f"{name} failed", str(exc)

    if name.startswith("mr_") or name == "repo_read_file":
        return await _execute_code_tool(name, args, ctx)

    if name == "handoff":
        role = str(args.get("role", "")).upper()
        summary = str(args.get("summary", "")).strip()
        if ctx.mode != "ticket":
            return False, "handoff not available", "Handoff only works inside a ticket thread."
        if role not in ROLES or role == ctx.role:
            return False, f"Cannot hand off to {role or '?'}", f"Pick another role from {', '.join(r for r in ROLES if r != ctx.role)}."
        if not summary:
            return False, "Handoff needs a summary", "Say what you did and what the next role must do."
        if role == "REVIEWER" and ctx.code and ctx.issue_key:
            # A review starts only on green CI: the platform checks, whatever the agent says.
            red = [m for m in await ctx.code.list_mrs("opened")
                   if m.issue_key == ctx.issue_key and m.pipeline == "failed"]
            if red:
                return False, "Handoff refused: CI failed", (
                    f"MR !{red[0].iid} for {ctx.issue_key} has failing CI. Fix it and push until CI passes "
                    f"(mr_get shows the log), then hand off."
                )
        ctx.handoff = {"role": role, "summary": summary}
        return True, f"Handoff → {role}", f"Recorded. {role} takes over after this turn (or after a human approves). Finish your reply now."

    if name == "deploy_status":
        if not ctx.deploy:
            return False, "No deploy pipeline", "This project has no deploy pipeline."
        st = await deploy_svc.status({"id": ctx.deploy["project_id"], "deploy_json": json.dumps(
            {k: v for k, v in ctx.deploy.items() if k not in ("envs", "project_id")})})
        lines = []
        for e in st.get("envs", []):
            line = (f"{e['name']} ({e['url']}): runs {e['version'] or '?'} ({'healthy' if e['ok'] else 'DOWN'}), "
                    f"Git asks for {e['target_version'] or '?'}; "
                    + ("deployed by CI after every merge" if e["auto_deploy"] else f"released from {e['promote_from']}"))
            if e.get("ready_version"):
                line += f"; {e['ready_version']} is ready to release"
            if e["protected"]:
                a = e.get("approval")
                line += (f"; protected, approved for {a['version']} by {a['member_name']}" if a
                         else f"; protected, no approval (needs {' or '.join(e['approver_roles'])})")
            lines.append(line)
        if st.get("ci") == "builtin" and st.get("builds"):
            from app.services import builder

            lines.append("Latest builds (the platform's own CI):")
            for b in st["builds"][:5]:
                lines.append(f"- {b['name']}: {b['result']}" + (f" ({b['detail']})" if b.get("detail") else ""))
                if b["result"] == "FAILURE":
                    full = builder.get_build(ctx.deploy["project_id"], b["number"]) or {}
                    lines.append("  log (end):\n" + (full.get("log") or "")[-1200:])
        return True, "Deploy status", "\n".join(lines) or "(no environments)"

    if name == "release":
        done = sum(1 for e in ctx.events if e.get("type") == "release")
        env = str(args.get("environment", "")).strip().lower()
        ok, title, out = await deploy_svc.release(ctx.deploy, env, ctx.role, done)
        if ok:
            ctx.events.append({"type": "release", "target": env})
        return ok, title, out

    if name == "wait_for" or name == "finish":
        if ctx.mode != "conductor":
            return False, f"{name} not available", "Only the ticket's orchestrator waits and finishes."
        if name == "wait_for" and str(args.get("event", "")).lower() == "merge":
            refused = await _merge_wait_refused(args, ctx)
            if refused:
                return refused
        return _conductor_step(name, args, ctx)

    if name == "delegate" and ctx.mode == "conductor":
        if not ctx.delegate:
            return False, "delegate not available", "No delegation in this turn."
        if ctx.delegations >= MAX_DELEGATIONS_PER_TURN:
            return False, "Delegation limit reached", (f"At most {MAX_DELEGATIONS_PER_TURN} delegations per turn: "
                                                       "wait_for an event or end your turn.")
        role = str(args.get("role", "")).upper()
        if role not in ROLES or role in ("DEVOPS", "PENTEST"):
            return False, f"Cannot delegate to {role or '?'}", "Delegate to BA, DEV, REVIEWER, TESTER, PO or PM."
        task = (f"Objective: {str(args.get('objective', '')).strip()}\n"
                f"Report back: {str(args.get('output', '')).strip()}\n"
                f"Boundaries: {str(args.get('boundaries', '')).strip()}")
        ctx.delegations += 1
        return await ctx.delegate(role, ctx.issue_key, task)

    if name == "delegate":
        if ctx.mode != "orchestrator" or not ctx.delegate:
            return False, "delegate not available", "Only the coordinator in the project thread can delegate."
        if ctx.delegations >= MAX_DELEGATIONS_PER_TURN:
            return False, "Delegation limit reached", f"At most {MAX_DELEGATIONS_PER_TURN} delegations per turn. Report back to the human."
        role = str(args.get("role", "")).upper()
        key = str(args.get("issue_key", "")).upper()
        if role not in ROLES or role == "PM":
            return False, f"Cannot delegate to {role or '?'}", "Delegate to BA, DEV, TESTER, DEVOPS or PO."
        task = (
            f"Objective: {args.get('objective', '').strip()}\n"
            f"Report back: {args.get('output', '').strip()}\n"
            f"Boundaries: {args.get('boundaries', '').strip()}"
        )
        ctx.delegations += 1
        return await ctx.delegate(role, key, task)

    if name == "penpot_draw_svg":
        return await _draw_svg(args, ctx)

    if "__" in name:  # an MCP server's tool, exposed as its own function
        slug, tool_name = name.split("__", 1)
        match = next((m for m in ctx.enabled_mcps if mcp_slug(m) == slug), None)
        if not match:
            return False, f"MCP '{slug}' not enabled", "Enable this MCP server in Agent Studio first."
        if tool_name not in [t["name"] for t in _mcp_tools(match)]:
            allowed = ", ".join(t["name"] for t in _mcp_tools(match))
            return False, f"MCP {match['name']} -> {tool_name} not allowed", (
                f"{tool_name} is not allowed on {match['name']}. Allowed: {allowed}."
            )
        outside = out_of_scope(ctx, json.dumps(args))
        if outside:
            return False, f"{match['name']} → {tool_name}: out of scope", (
                f"Refused: {', '.join(outside[:3])} is outside this project's scope ({', '.join(ctx.scope)}).")
        if tool_name == "triggerBuild":  # never on an allowlist the platform writes; refused if someone adds it
            return False, f"{match['name']} → triggerBuild refused", (
                "Jenkins jobs are not started from here. CI runs by itself after a merge; releases go through the "
                "`release` tool.")
        if tool_name == "browser_take_screenshot" and "filename" in args:
            # With a filename Playwright only writes a file on its own side and returns no image, so neither the
            # thread nor the model would see it. The platform saves every returned image itself.
            args = {k: v for k, v in args.items() if k != "filename"}
        args, save_as = spec_tools.prepare(slug, tool_name, args)
        whole = (slug == spec_tools.DRAWIO_SLUG and tool_name == "create_diagram"  # the diagram XML must arrive whole
                 or f"{slug}__{tool_name}" in MCP_OUTPUT_LIMITS)  # cut later, at its own limit, saying so
        ok, out, images = await call_mcp_tool_full(match, tool_name, args, limit=None if whole else 6000)
        if ok and slug == "penpot" and out.startswith("Tool execution failed"):
            ok = False  # Penpot reports a failed execute_code as text, without isError: show it as failed
        if not ok and slug == "penpot":
            out += penpot_hint(out)
        ok, out = await spec_tools.finish(slug, tool_name, ok, out, save_as, ctx.server)
        if save_as:
            args = {**args, "save_as": save_as}
        for img in images[:2]:
            url = _save_image(img)
            ctx.last_images.append(url)
            ctx.images.append({**img, "url": url})
            out += f"\n[screenshot saved: {url}]"
        return ok, f"{match['name']} → {tool_name}" + _arg_hint(args), out

    if name == "call_mcp_tool":
        mcp_name = str(args.get("mcp_name", "")).lower()
        tool_name = str(args.get("tool_name", ""))
        match = next((m for m in ctx.enabled_mcps if mcp_name in m["name"].lower()), None)
        if not match:
            return False, f"MCP '{mcp_name}' not enabled", "Enable this MCP server in Agent Studio first."
        allowed = match.get("allowed_tools") or []
        if (allowed and tool_name not in allowed) or tool_name in (match.get("blocked_tools") or []):
            return False, f"MCP {match['name']} -> {tool_name} not allowed", (
                f"{tool_name} is not allowed on {match['name']}. Allowed: {', '.join(allowed)}."
            )
        outside = out_of_scope(ctx, json.dumps(args.get("arguments") or {}))
        if outside:
            return False, f"MCP {match['name']} -> {tool_name}: out of scope", (
                f"Refused: {', '.join(outside[:3])} is outside this project's scope ({', '.join(ctx.scope)}).")
        ok, out = await call_mcp_tool(match, tool_name, args.get("arguments") or {})
        return ok, f"MCP {match['name']} -> {tool_name}", out

    return False, f"Unknown tool {name}", f"Unsupported tool: {name}"


def screenshots_dir() -> Path:
    d = settings.data_path / "screenshots"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _save_image(img: dict[str, str]) -> str:
    ext = {"image/jpeg": "jpg", "image/webp": "webp"}.get(img.get("mimeType", ""), "png")
    name = f"{uuid.uuid4().hex[:16]}.{ext}"
    (screenshots_dir() / name).write_bytes(base64.b64decode(img["data"]))
    return f"/api/screenshots/{name}"


_VISION_CACHE: dict[str, bool] = {}


_TOOL_MARKUP = re.compile(r"<[｜|]\s*(?:DSML|tool[▁_ ]calls?)[^>]*>.*", re.S | re.I)


def strip_tool_markup(text: str) -> str:
    """Drop tool calls a model wrote out as text (DeepSeek's <｜DSML｜tool_calls> markup) from a reply."""
    return _TOOL_MARKUP.sub("", text).strip()


async def model_accepts_images(model: str) -> bool:
    """Whether the model takes image input, per the provider's model list (OpenRouter /models). Cached."""
    if model not in _VISION_CACHE:
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(settings.llm_base_url.rstrip("/") + "/models")
            for m in resp.json().get("data", []):
                _VISION_CACHE[m["id"]] = "image" in ((m.get("architecture") or {}).get("input_modalities") or [])
        except Exception:
            pass
        _VISION_CACHE.setdefault(model, False)
    return _VISION_CACHE[model]


def live_hint(args: dict[str, Any]) -> str:
    """What a running tool call is about, for the live view: the command, else the first telling argument."""
    for k in ("command", "path", "file_path", "role", "event", "iid", "task", "save_as", "issueIdOrKey", "key", "jql",
              "url", "jobFullName", "summary", "element", "outcome"):
        if args.get(k) not in (None, ""):
            return str(args[k]).strip().replace("\n", " ")[:160]
    return ""


def _arg_hint(args: dict[str, Any]) -> str:
    """A short label for the UI: the first identifying argument of an MCP call, e.g. PAY-412 or a URL."""
    for k in ("save_as", "issueIdOrKey", "jql", "url", "jobFullName", "projectKey", "summary", "element"):
        if args.get(k):
            return f" {str(args[k])[:60]}"
    return ""


async def _merge_wait_refused(args: dict[str, Any], ctx: TurnContext) -> tuple[bool, str, str] | None:
    """wait_for merge only once the MR has an approval on the code host: a verdict that is only written in an agent's
    report is not a review (REVIEWER can run out of rounds before mr_review). Without a REVIEWER agent a person
    reviews, so there is nothing to check."""
    iid = int(args.get("mr_iid") or 0)
    if not ctx.code or "REVIEWER" not in ctx.agents or iid <= 0:
        return None
    try:
        mr = await ctx.code.get_mr(iid)
    except CodeHostError as exc:
        return False, f"MR !{iid} not readable", str(exc)
    if mr.state != "opened" or mr.approved_by:
        return None
    why = "REVIEWER requested changes" if mr.changes_requested else "the merge request has no approval"
    return False, f"MR !{iid} is not approved", (
        f"Not recorded: {why} (mr_get: {mr.line()}). A verdict that is only written in a report does not count; "
        f"it must be given with mr_review. Delegate REVIEWER to give its verdict on !{iid} with mr_review"
        + (" (DEV first, if changes were requested)" if mr.changes_requested else "")
        + ", then check mr_get and wait_for merge.")


def _conductor_step(name: str, args: dict[str, Any], ctx: TurnContext) -> tuple[bool, str, str]:
    """wait_for / finish: recorded in ctx.events; services/orchestrator.py acts on the last one after the turn."""
    if name == "finish":
        outcome = str(args.get("outcome", "")).lower()
        summary = str(args.get("summary", "")).strip()
        if outcome not in ("done", "blocked") or not summary:
            return False, "finish needs outcome and summary", "outcome: done or blocked; summary: what and why."
        ctx.events.append({"type": "finish", "outcome": outcome, "summary": summary})
        return True, f"Finish: {outcome}", "Recorded. End your turn now with a short report."
    event = str(args.get("event", "")).lower()
    wait: dict[str, Any] = {"type": "wait", "event": event}
    if event in ("ci", "merge"):
        iid = int(args.get("mr_iid") or 0)
        if iid <= 0:
            return False, f"wait_for {event} needs mr_iid", "Give the merge request number, e.g. 3 for !3."
        wait["mr_iid"] = iid
    elif event == "deploy":
        env = str(args.get("environment", "")).strip().lower()
        version = str(args.get("version", "")).strip().lower()[:7]
        names = [e["name"] for e in (ctx.deploy or {}).get("envs", [])]
        if env not in names or len(version) < 7:
            return False, "wait_for deploy needs environment and version", (
                f"environment: one of {', '.join(names) or '(none: no deploy pipeline)'}; version: the 7-letter commit.")
        wait.update(environment=env, version=version)
    elif event == "human":
        question = str(args.get("question", "")).strip()
        if not question:
            return False, "wait_for human needs a question", "Say what you need from a person."
        wait["question"] = question
    else:
        return False, f"Unknown event {event or '?'}", f"One of: {', '.join(WAIT_EVENTS)}."
    ctx.events.append(wait)
    what = {"ci": f"the CI result of MR !{wait.get('mr_iid')}", "merge": f"a person to merge MR !{wait.get('mr_iid')}",
            "deploy": f"{wait.get('environment')} to run {wait.get('version')}", "human": "a person's answer"}[event]
    return True, f"Wait for {what}", "Recorded. End your turn now with a 1-3 line status; you are woken when it happens."


def _first_read(ctx: TurnContext, summary: str, out: str) -> tuple[bool, str, str]:
    """The same content read twice in one turn (same file again, a branch and its head commit, the diff again) is not
    sent again: models re-read instead of deciding, and run out of rounds (a REVIEWER read app.py 11 times)."""
    key = hashlib.sha256(out.encode()).hexdigest()
    first = ctx.reads.get(key)
    if first is not None:
        nudge = (" Give your verdict with mr_review now." if ctx.role == "REVIEWER" else "")
        return True, f"{summary}: already read", (
            f"Same content as your earlier call in this turn ({first}); it is above in this conversation. Do not read "
            f"it again: use what you have.{nudge}")
    ctx.reads[key] = summary
    return True, summary, out


async def _execute_code_tool(name: str, args: dict[str, Any], ctx: TurnContext) -> tuple[bool, str, str]:
    if not ctx.code:
        return False, "No repository", "This project has no working repository connection. Set it up under Code."
    allowed = ["mr_list", "mr_get"] if ctx.mode in ("orchestrator", "conductor") else code_tools_for(ctx.role)
    if name not in allowed:
        return False, f"{name} not allowed", f"The {ctx.role or 'this'} agent cannot use {name}."
    code = ctx.code
    try:
        if name == "mr_list":
            mrs = await code.list_mrs(str(args.get("state") or "opened"))
            return True, f"MRs ({args.get('state') or 'opened'})", "\n".join(
                m.line() + (f" · {m.issue_key}" if m.issue_key else "") for m in mrs) or "(no merge requests)"
        if name == "mr_create":
            branch = str(args.get("source_branch", "")).strip()
            title = str(args.get("title", "")).strip() or branch
            if ctx.issue_key and ctx.issue_key not in title.upper():
                title = f"{ctx.issue_key}: {title}"
            mr = await code.create_mr(branch, title, str(args.get("description", "")), ctx.author, ctx.issue_key)
            from app.services import mr_ci

            if await mr_ci.test_head(code.project, mr):  # a generated pipeline: the platform starts the test job
                mr.pipeline = "running"
            ctx.events.append({"type": "mr_opened", "iid": mr.iid, "title": mr.title, "pipeline": mr.pipeline})
            out = mr.line() + (f"\n{mr.url}" if mr.url else "")
            if mr.pipeline == "failed":
                return False, f"MR !{mr.iid} opened ({branch}) — CI FAILED", (
                    f"{out}\nCI FAILED. Fix the failures, commit and push to the same branch (CI runs again on the "
                    f"new head; check it with mr_get). Do not hand off to REVIEWER and do not report the work as done "
                    f"until CI passes.\nCI log (end):\n{mr.pipeline_log[-1500:]}"
                )
            return True, f"MR !{mr.iid} opened ({branch})", out
        iid = int(args.get("iid") or 0) if name != "repo_read_file" else 0
        if name == "mr_get":
            mr = await code.get_mr(iid)
            if mr.state == "opened" and mr.pipeline == "none":  # a push the platform has not seen yet: test it now
                from app.services import mr_ci

                if await mr_ci.test_head(code.project, mr):
                    mr.pipeline = "running"
            notes = "\n".join(f"- [{n['kind']}] {n['author']}: {n['body'][:600]}" for n in mr.notes[-8:])
            log = f"\nCI log (end):\n{mr.pipeline_log[-1500:]}" if mr.pipeline_log else ""
            if mr.state == "opened" and await code.changed_file_count(mr.source_branch) == 0:
                log += (f"\nNO CHANGES: this merge request changes no file against {mr.target_branch}, so its CI "
                        "result is an old commit's and merging it does nothing. The work it names is not on its "
                        "branch: it must be pushed there, or the MR closed and one opened from the branch with the "
                        "work.")
            return True, f"MR !{iid}: CI {mr.pipeline}", (
                f"{mr.line()}\nAuthor: {mr.author} · head {mr.sha[:10]}\n{mr.description}\n"
                f"Notes:\n{notes or '(none)'}{log}"
            )
        if name in ("mr_diff", "repo_read_file"):
            if name == "mr_diff":
                summary, out = f"Diff of MR !{iid}", await code.diff(iid)
            else:
                path, ref = str(args.get("path", "")), str(args.get("ref") or "")
                summary, out = f"Read {path}@{ref or code.default_branch}", await code.read_file(path, ref)
            return _first_read(ctx, summary, out)
        if name == "mr_comment":
            body = str(args.get("body", "")).strip()
            await code.comment(iid, ctx.author, body)
            return True, f"Comment on MR !{iid}", body
        if name == "mr_review":
            verdict = str(args.get("verdict", ""))
            if verdict not in ("approve", "request_changes"):
                return False, "Invalid verdict", "verdict must be approve or request_changes"
            body = str(args.get("body", "")).strip()
            result = await code.review(iid, ctx.author, verdict, body)
            ctx.events.append({"type": "mr_review", "iid": iid, "verdict": verdict, "result": result})
            after = ("A human maintainer merges it; do not hand off." if verdict == "approve"
                     else "Hand the ticket back to DEV with the fixes.")
            return True, f"Review MR !{iid}: {result}", f"Recorded: {result}. {after}"
    except CodeHostError as exc:
        return False, f"{name} failed", str(exc)
    except (TypeError, ValueError) as exc:
        return False, f"{name} failed", f"Bad arguments: {exc}"
    return False, f"Unknown tool {name}", f"Unsupported tool: {name}"


def history_messages(history: list[dict[str, Any]], my_role: str) -> list[dict[str, Any]]:
    """Thread history as chat messages, keeping who said what.

    Only this role's own earlier replies are `assistant` turns. Another role's reply goes in as a `user` message
    marked [colleague], with the tools it used, so the model neither takes it for its own words nor loses
    what the colleague actually did.
    """
    out: list[dict[str, Any]] = []
    for h in history:
        if h["sender_type"] == "human":
            out.append({"role": "user", "content": f"[{h['sender_name']}, {h['role']}]: {h['content']}"})
        elif h["sender_type"] == "system":
            out.append({"role": "user", "content": f"[platform note]: {h['content']}"})
        elif h["role"] == my_role:
            out.append({"role": "assistant", "content": h["content"]})
        else:
            done = "; ".join(tc["summary"] for tc in (h.get("tool_calls") or [])[:8])
            out.append({
                "role": "user",
                "content": f"[colleague {h['sender_name']} ({h['role']} agent)]: {h['content']}"
                + (f"\n(Tools it used: {done})" if done else ""),
            })
    return out


NO_MODEL = ("⚠️ No model is configured, so the agent cannot work. Set LLM_API_KEY (and LLM_BASE_URL, LLM_MODEL) "
            "in backend/.env and restart the backend.")


async def run_agent_turn(
    *,
    project: dict[str, Any],
    issue: Issue | None,
    history: list[dict[str, Any]],
    user_message: str,
    agent_cfg: dict[str, Any],
    ctx: TurnContext,
) -> tuple[str, list[ToolCallRecord], str]:
    """
    Runs one agent turn in a project thread (an issue's thread when `issue` is set, else the project thread).
    Calls the model (an OpenAI-compatible API, LLM_API_KEY) with real tool calling. There is no agent without a model.
    Returns (reply_text, tool_calls, llm_mode).
    """
    if not settings.llm_api_key.strip():
        return NO_MODEL, [], "no_llm"
    async with mcp_session_scope():  # one MCP session per server for the whole turn (a browser keeps its page)
        return await _run_llm_agent(
            project=project, issue=issue, history=history, user_message=user_message, agent_cfg=agent_cfg, ctx=ctx
        )


async def _run_llm_agent(
    *,
    project: dict[str, Any],
    issue: Issue | None,
    history: list[dict[str, Any]],
    user_message: str,
    agent_cfg: dict[str, Any],
    ctx: TurnContext,
) -> tuple[str, list[ToolCallRecord], str]:
    mcp_list = ", ".join(
        f"{m['name']} (functions {mcp_slug(m)}__*)" if m.get("tool_schemas")
        else f"{m['name']} ({', '.join(m.get('allowed_tools') or m['discovered_tools'])}, via call_mcp_tool)"
        for m in ctx.enabled_mcps
    ) or "None"
    jira_mcp = next((m for m in ctx.enabled_mcps if mcp_slug(m) == "jira"), None)
    jira_how = (
        f"Jira is reached through the Jira MCP functions (jira__*): project key {ctx.jira_key}, e.g. "
        "jira__searchJiraIssuesUsingJql, jira__getJiraIssue, jira__createJiraIssue, jira__addOrEditJiraIssueComment. "
        "cloudId can be left out.\n"
        if jira_mcp else "You have no Jira tools: Jira MCP is not enabled for you.\n"
    )
    srv = ctx.server
    srv_desc = (
        f"your sandbox {srv['name']} (a container of your own with Node 20 and Python; read_only={bool(srv['read_only'])}). "
        f"bash starts in the workspace root {srv.get('work_dir') or '.'}; use paths relative to it and do not cd "
        "outside it. To let a human see a web server (dev server, API, report), start it in the background "
        "listening on 0.0.0.0, e.g. `npm run dev -- --host 0.0.0.0 --port 5173 > dev.log 2>&1 &`, then tell them to "
        "open Servers → Preview → that port. Never use port 8888."
        if srv and srv["exec_mode"] == "sandbox"
        else "none (no sandbox: you cannot run commands)"
    )
    jira_desc = f"{ctx.jira_key} ({project.get('jira_mode', 'mock')})" if ctx.jira else "not connected"
    me = f"{agent_cfg['display_name']} ({agent_cfg['role']} agent)"
    if ctx.mode == "orchestrator":
        system_prompt = (
            f"You are {me}, the coordinator of this project's role agents.\n"
            f"Project: {project['name']} · Linked Jira project: {jira_desc}\n"
            f"{jira_how}"
            "You do not run commands yourself. You find out what needs doing in Jira and give the work to role "
            "agents with `delegate`: BA writes specs, DEV codes on the developer's server, TESTER tests on the TEST "
            "server, DEVOPS works on STAGING/PRODUCTION (always waits for a human to approve).\n"
            "Rules for delegating:\n"
            "- One delegation per ticket per turn, at most 3 per turn. Never give two agents the same ticket at once.\n"
            "- Give each delegation a concrete objective, what to report back, and boundaries "
            "(what not to touch). The agent sees only the ticket and your task, not this conversation.\n"
            "- Only delegate what the human asked for or clearly implied; ask if the request is ambiguous.\n"
            "When done, report per ticket: what was done, what is waiting for approval, and the next step."
        )
    elif ctx.mode == "conductor" and issue:
        system_prompt = conductor_prompt(project, issue, ctx)
    else:
        focus = (
            f"This is the thread of ticket {issue.key}. The ticket as it is in Jira now:\n{_issue_text(issue)}\n"
            if issue
            else "This is the project-wide thread, not tied to one ticket. Search Jira to find tickets.\n"
        )
        branch_hint = f"{issue.key}-short-description" if issue else "<TICKET>-short-description"
        code_flow = ""
        if ctx.code and agent_cfg["role"] == "DEV":
            code_flow = (
                f"Code flow: the default branch {ctx.code.default_branch} is protected: never push to it. Start "
                f"from an up-to-date "
                f"{ctx.code.default_branch} on a branch named like {branch_hint} "
                f"(git fetch origin && git checkout -B <branch> origin/{ctx.code.default_branch}, or keep using the "
                "ticket's branch if it is still on origin after `git fetch --prune origin`). Commit, `git push -u origin "
                f"<branch>`, check that `git log --oneline origin/{ctx.code.default_branch}..<branch>` lists your "
                "commits, open a merge request with "
                "mr_create, then hand off to REVIEWER. When review asks for changes, fix them on the same branch and "
                "push again: the MR and its CI update.\n"
                "Web pages: a test that only finds the right text in the HTML does not show the page works. Before "
                "you push, run `node --check` on every inline <script> of the pages you serve (Node is in your "
                "sandbox): a syntax error, e.g. doubled braces {{ }} left by a template that is not formatted, means "
                "the page does nothing. A test that runs node must skip when node is not installed: CI's test image may not "
                "have it.\n"
            )
            code_flow += ci_test_note(ctx.deploy)
        elif ctx.code and agent_cfg["role"] == "REVIEWER":
            code_flow = (
                "Review flow: find this ticket's open MR with mr_list, read it with mr_get (CI result) and mr_diff; "
                "use repo_read_file only for code the diff does not show (do not re-read the same file). The CI "
                "result is the one mr_get shows; do not look for it elsewhere. Request changes if CI failed, tests are "
                "missing, or the change does not meet the ticket. Judge the diff, not the MR description: if the diff is "
                "empty or does not contain what the description claims, request changes. Aim to give your verdict within about 8 tool calls; "
                "give exactly one verdict with mr_review, as soon as you have it: a verdict only written in your reply does not "
                "count (the MR stays 'not reviewed' and nobody can merge). Each file once is enough: a repeat read only "
                "returns a reminder. After request_changes, hand off to "
                "DEV with the numbered fixes. After approve, do not hand off: a human maintainer merges, and the "
                "platform hands the ticket to TESTER after the merge.\n"
            )
        browser = next((m for m in ctx.enabled_mcps if mcp_slug(m) == "playwright"), None)
        if browser:
            code_flow += (
                "Browser: to check a web UI, open it with playwright__browser_navigate, read the page structure with "
                "playwright__browser_snapshot, act with browser_click / browser_type / browser_fill_form (they take "
                "the ref from the snapshot), and look at it with playwright__browser_take_screenshot. Report what you "
                "saw against the acceptance criteria, and close the browser (browser_close) when done.\n"
            )
        if agent_cfg["role"] == "TESTER":
            code_flow += (
                ("UI criteria count only when you did them in the browser as a user would (type, click, filter) and "
                 "saw the result; reading the HTML or the code is not testing the page.\n") if browser else
                ("You have no browser in this project. For a web page, at least save it with curl and run `node "
                 "--check` on each inline <script> (Node is in your sandbox): a syntax error means the page does "
                 "nothing, which fails its UI criteria. Report the UI criteria you could not do as a user as "
                 "'not verified (no browser)', never as passed.\n")
            )
        if ctx.target_url:
            code_flow += (
                f"Product verification: the product under test is {ctx.target_url}. This project has no "
                "repository and no deployments: you test the running product only. Scope: "
                f"{', '.join(ctx.scope)} (and their subdomains). Never send a request to any other host; the "
                "platform refuses tool calls and commands that name one. Report each result in Jira: what you "
                "checked, what you saw (with the screenshot or response), and steps to reproduce a failure.\n"
            )
        if ctx.deploy and ctx.deploy.get("envs"):
            code_flow += (
                f"Deployments ({ci_name(ctx.deploy)} builds, {rollout_by(ctx.deploy)} deploys from Git). Environments, "
                "in pipeline order:\n"
                + describe_pipeline(ctx.deploy) + "\n"
                "GET <url>/health shows the version (the 7-letter commit) an environment runs. Every merge to main is "
                f"tested and built by {ci_name(ctx.deploy, job=True)}, which deploys it to the environments "
                "deployed by CI; nobody deploys with bash.\n"
            )
            qa = qa_env(ctx.deploy)
            if agent_cfg["role"] == "TESTER" and qa:
                code_flow += (
                    f"QA happens on {qa['name']} ({qa['url']}): first wait until its /health shows the merged "
                    "version (poll with curl for up to ~3 minutes), then check the acceptance criteria against the "
                    "running service (its API, and its page in the browser if you have one). When QA passes, hand "
                    "off to DEVOPS for the release; when it fails, hand back to DEV.\n"
                )
            if agent_cfg["role"] == "DEVOPS":
                code_flow += (
                    "Release flow: deploy_status shows what runs where and what is ready. Release with the `release` "
                    "tool, one environment per turn, the one the human asked for (or the next one after QA when "
                    f"work was handed to you). Then check the build with {ci_check(ctx.deploy)}, wait until that "
                    "environment's /health shows the new version, smoke-test it (health + one API call), report, and "
                    "stop: the next environment needs a human to ask again. If release says the environment needs an "
                    "approval, tell the human who must approve it in Deployments and stop. If a check fails, say so "
                    "plainly and do not continue.\n"
                )
        if any(mcp_slug(m) == "penpot" for m in ctx.enabled_mcps):
            code_flow += (
                "Design (Penpot): the project's Penpot design file is open for you. Call penpot__high_level_overview "
                "once before drawing. Draw each screen with penpot_draw_svg: write the screen as one SVG (its width "
                "and height the screen's) and it becomes a board named '<ISSUE-KEY> <screen>' of Penpot shapes and "
                "editable texts, one call per screen. Build screens from shapes and text (not images), and keep "
                "earlier boards unless the ticket says otherwise. penpot__execute_code runs JavaScript against the "
                "Penpot plugin API (`penpot`): use it only to change something already drawn, and "
                "penpot__penpot_api_info to look up an API you are unsure of. After drawing, check each board with "
                "penpot__export_shape and describe in the ticket which boards you made.\n"
            ) + PENPOT_CHEAT_SHEET
        if ctx.code:
            code_flow += spec_flow(agent_cfg["role"], branch_hint, ctx)
        handoff_rule = (
            "When your part of this ticket is done, call `handoff` with the next role and a summary of what you did. "
            "Do not hand off before your part is done, and do not do the next role's work yourself.\n"
            if ctx.mode == "ticket"
            else ""
        )
        system_prompt = (
            f"You are {me}. {agent_cfg['system_prompt']}\n\n"
            f"Project: {project['name']} · Linked Jira project: {jira_desc}\n"
            f"{focus}"
            f"Attached server: {srv_desc if agent_cfg['role'] not in NO_SHELL_ROLES else 'none (no shell)'}\n"
            f"{await repo_note(ctx)}"
            f"{code_flow}"
            f"Enabled MCP servers: {mcp_list}\n"
            "Messages marked [colleague] come from other role agents working on this project; they are not yours. "
            f"{jira_how}"
            "Use tools when helpful. Record meaningful progress on the ticket as a Jira comment.\n"
            "A tool result that starts with [FAILED] did not do what you asked; for commands chained with &&, the "
            "ones after the failing command did not run. Fix it or report it as failed: never report, hand off or "
            "build on a step whose result you have not seen succeed.\n"
            f"{handoff_rule}"
            "Your final message is the report the human reads: what you did, the result, and what comes next. "
            "Keep it short. Do not think aloud in it, quote these instructions or change your mind mid-message."
        )

    tools = _openai_tool_specs(ctx.enabled_mcps, ctx.jira_key, ctx.mode, ctx.role, has_code=ctx.code is not None,
                               deploy=ctx.deploy)
    model = agent_cfg["model"] or settings.llm_default_model
    recorded_calls: list[ToolCallRecord] = []
    project_id = ctx.project_id or project["id"]
    thread_key = ctx.thread_key or (issue.key if issue else "_project")
    run = live.start(project_id, thread_key, agent_cfg["role"], agent_cfg["display_name"])  # shown live in the thread

    async def execute(name: str, args: dict[str, Any]) -> tuple[bool, str, str]:
        ctx.last_images = []
        run.step_start(name, live_hint(args))
        try:
            ok, summary, output = await _execute_tool(name, args, ctx)
        except Exception as exc:  # a tool failing is something the model should see, not a crashed turn
            ok, summary, output = False, f"{name} failed", f"{type(exc).__name__}: {exc}"
        recorded_calls.append(ToolCallRecord(tool=name, summary=summary, output=output[:2500], ok=ok,
                                             images=ctx.last_images))
        run.step(name, summary, ok, output, ctx.last_images)
        return ok, summary, output

    async def pending_images() -> list[BaseMessage]:
        # Tool results carry text only, so screenshots reach the model as a user message right after them.
        if not ctx.images:
            return []
        images, ctx.images = ctx.images[-2:], []
        if await model_accepts_images(model):
            return [HumanMessage(content=[
                {"type": "text", "text": "[platform note]: the screenshot(s) the tools above returned."},
                *({"type": "image_url", "image_url": {"url": f"data:{i['mimeType']};base64,{i['data']}"}}
                  for i in images),
            ])]
        return [HumanMessage(f"[platform note]: your model ({model}) cannot view images; the screenshot was saved "
                             "for humans. Use the page snapshot instead.")]

    try:
        turn = await run_graph_turn(
            thread_id=thread_id_for(project_id, thread_key, agent_cfg["role"]),
            role=agent_cfg["role"],
            model=model,
            system_prompt=system_prompt,
            tool_specs=tools,
            execute=execute,
            history=history,
            user_message=user_message,
            asked_msg_id=ctx.asked_msg_id,
            to_chat=history_messages,
            max_rounds=MAX_TOOL_ROUNDS,
            warn_before=LAST_ROUNDS_WARNING,
            pending_images=pending_images,
            callbacks=[live.TokenStream(run)],
            output_limits=MCP_OUTPUT_LIMITS,
        )
    except BaseException as exc:  # failed or cancelled (Stop): the run ends without a message
        live.end(run, error=f"{type(exc).__name__}: {exc}"[:300] or "stopped")
        raise
    live.end(run)
    ctx.thinking = keep_thinking(turn.thinking)
    text = strip_tool_markup(turn.text)
    if turn.limit_hit:
        note = (f"⚠️ Stopped at the tool-call limit ({MAX_TOOL_ROUNDS} rounds) before finishing; "
                f"ask the agent to continue.\n\n")
        return note + (text or "(No summary.)"), recorded_calls, "live_llm"
    return text or "(No response)", recorded_calls, "live_llm"

