from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field

RoleType = Literal["PO", "PM", "BA", "DEV", "REVIEWER", "TESTER", "DEVOPS", "PENTEST", "TECH_LEAD", "ORCHESTRATOR"]
# TECH_LEAD: a person, no agent. ORCHESTRATOR: the platform's own agent that runs one ticket (services/orchestrator.py).
# Agents run only in their own sandbox. Rows made before that may still say project_env / ssh / docker / local:
# they are listed but run nothing.
ServerScope = str
EnvTier = str
ExecMode = str


class ProjectOut(BaseModel):
    id: str
    name: str
    key: str
    description: str
    created_at: str
    jira_mode: str = "mock"
    jira_project_key: str = ""
    git_mode: str = "none"
    template: str = ""  # app.project_templates id; '' for projects made before templates
    target_url: str = ""  # PV: the product under verification
    scope: list[str] = []  # PV: hosts the agents may reach


class ProjectFromTemplate(BaseModel):
    template: str
    name: str
    key: str
    description: str = ""
    fields: dict[str, str] = {}
    slots: dict[str, dict[str, Any]] = {}  # slot id -> {"provider": id, "values": {field: value}}
    agents: list[dict[str, str]] = []  # [{"role", "owner", "email"}]
    people: dict[str, dict[str, str]] = {}  # role -> {"name", "email"}
    pipeline: dict[str, Any] = {}  # {"values": {field: value}, "files": {path: Jenkinsfile edited by hand}}


class ToolCredentials(BaseModel):
    values: dict[str, str]


class MemberCreate(BaseModel):
    name: str
    email: str
    role: RoleType


class MemberOut(BaseModel):
    id: str
    project_id: str
    name: str
    email: str
    role: RoleType
    is_maintainer: bool = False


class ServerCreate(BaseModel):
    """A member's sandbox: a pod in the cluster that clones with the project's GitLab token."""
    project_id: str
    name: str
    owner_member_id: str
    work_dir: str = "/workspace/repo"
    runtime_stack: str = "Sandbox"
    read_only: bool = False


class ServerUpdate(BaseModel):
    name: str | None = None
    work_dir: str | None = None
    runtime_stack: str | None = None
    read_only: bool | None = None


class ServerOut(BaseModel):
    id: str
    project_id: str
    name: str
    scope: ServerScope
    env_tier: EnvTier
    owner_member_id: str | None = None
    exec_mode: ExecMode
    host: str
    port: int
    username: str
    ssh_key_path: str
    docker_container: str
    work_dir: str
    runtime_stack: str
    read_only: bool
    status: str


class ExecCommandRequest(BaseModel):
    command: str = Field(..., min_length=1, max_length=4000)
    timeout_seconds: int = Field(default=30, ge=1, le=120)


class PreviewRequest(BaseModel):
    sender_member_id: str
    port: int


class ExecCommandResult(BaseModel):
    server_id: str
    server_name: str
    exec_mode: ExecMode
    command: str
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    blocked: bool = False


class FileReadRequest(BaseModel):
    path: str


class FileWriteRequest(BaseModel):
    path: str
    content: str


class AgentConfigUpdate(BaseModel):
    display_name: str | None = None
    model: str | None = None
    system_prompt: str | None = None
    default_server_id: str | None = None


class AgentConfigOut(BaseModel):
    id: str
    project_id: str
    member_id: str
    role: RoleType
    display_name: str
    model: str
    system_prompt: str
    default_server_id: str | None = None


class McpServerCreate(BaseModel):
    member_id: str
    name: str
    category: str = "Custom"
    transport: Literal["http", "sse"] = "http"
    url: str = ""
    description: str = ""
    enabled: bool = True
    headers: dict[str, str] = Field(default_factory=dict)
    allowed_tools: list[str] = Field(default_factory=list)


class McpAuth(BaseModel):
    """basic: username + token (e.g. a Jenkins API token); bearer: token only; query: the token goes in the URL
    query parameter `param` (Penpot MCP's ?userToken=), added only when the server is called."""
    type: Literal["basic", "bearer", "query", "none"]
    username: str = ""
    token: str = ""
    param: str = "userToken"


class McpServerUpdate(BaseModel):
    name: str | None = None
    url: str | None = None
    description: str | None = None
    enabled: bool | None = None
    # Header values sent back as the mask keep the stored value; they are never returned in clear.
    headers: dict[str, str] | None = None
    auth: McpAuth | None = None
    allowed_tools: list[str] | None = None


class McpServerOut(BaseModel):
    id: str
    member_id: str
    name: str
    category: str
    transport: str
    url: str
    description: str
    enabled: bool
    headers: dict[str, str] = Field(default_factory=dict)  # values masked
    discovered_tools: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)  # empty: all discovered tools


class ToolCallRecord(BaseModel):
    tool: str
    summary: str
    output: str
    ok: bool = True
    images: list[str] = Field(default_factory=list)  # URLs of screenshots the tool returned


JiraMode = Literal["mock", "cloud", "server"]


class JiraConfigOut(BaseModel):
    jira_mode: JiraMode
    jira_base_url: str
    jira_email: str
    jira_project_key: str
    has_token: bool
    status_map: dict[str, str] = Field(default_factory=dict)


class JiraConfigUpdate(BaseModel):
    jira_mode: JiraMode | None = None
    jira_base_url: str | None = None
    jira_email: str | None = None
    jira_project_key: str | None = None
    # Empty or missing keeps the stored token; it is never sent back to the browser.
    jira_api_token: str | None = None
    status_map: dict[RoleType, str] | None = None


class IssueOut(BaseModel):
    key: str
    summary: str
    description: str
    status: str
    status_category: str
    issue_type: str = ""
    priority: str = ""
    assignee: str = ""
    url: str = ""
    updated: str = ""
    comments: list[dict[str, str]] = Field(default_factory=list)


class IssueCreate(BaseModel):
    summary: str = Field(..., min_length=1, max_length=255)
    description: str = ""
    issue_type: str = "Task"


class IssueTransition(BaseModel):
    status: str


class PendingHandoff(BaseModel):
    role: RoleType
    summary: str
    from_role: RoleType
    from_name: str
    reason: str = ""


class OrchestrationOut(BaseModel):
    """The orchestrator of one ticket: what it is doing, or what wakes it next."""
    thread_key: str
    state: Literal["running", "waiting", "done", "blocked", "stopped"]
    waiting: dict[str, Any] = Field(default_factory=dict)  # {"event": "ci" | "merge" | "deploy" | "human", ...}
    turns: int = 0
    delegations: int = 0
    started_by: str = ""  # the member's name
    summary: str = ""
    started_at: str
    updated_at: str


class ThreadOut(BaseModel):
    thread_key: str
    active_role: RoleType
    updated_at: str
    pending_handoff: PendingHandoff | None = None
    orchestration: str = ""  # the ticket orchestrator's state, "" when it never ran


class ThreadMessageOut(BaseModel):
    id: str
    thread_key: str
    sender_type: Literal["human", "agent", "system"]
    sender_name: str
    role: RoleType
    content: str
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    target_server_id: str | None = None
    created_at: str
    thinking: str = ""  # the agent's thinking during the turn (services/thinking.py)


class ThreadChatRequest(BaseModel):
    sender_member_id: str
    message: str = Field(..., min_length=1, max_length=8000)
    target_server_id: str | None = None


class HandoffDecision(BaseModel):
    sender_member_id: str


class ThreadChatResponse(BaseModel):
    # Everything this request added to the thread, in order: the human message (if any), each agent's reply,
    # and platform notes (handoffs, approvals).
    messages: list[ThreadMessageOut]
    switched_server_id: str | None = None
    active_role: RoleType
    issue: IssueOut | None = None
    pending_handoff: PendingHandoff | None = None
    llm_mode: str


# ---------------------------------------------------------------- code host (git repository + merge requests)

GitMode = Literal["gitlab", "none"]  # the repository is in GitLab, or there is none


class CodeConfigOut(BaseModel):
    git_mode: str  # GitMode; a project from before Platform git was removed still says "local"
    git_base_url: str
    git_project_path: str
    git_default_branch: str
    has_token: bool
    remote_url: str = ""
    web_url: str = ""


class CodeConfigUpdate(BaseModel):
    git_mode: GitMode | None = None
    git_base_url: str | None = None
    git_project_path: str | None = None
    git_default_branch: str | None = None
    # Empty or missing keeps the stored token; it is never sent back to the browser.
    git_token: str | None = None


class MergeRequestOut(BaseModel):
    iid: int
    title: str
    description: str
    source_branch: str
    target_branch: str
    state: str
    author: str
    issue_key: str
    url: str
    sha: str
    pipeline: str
    approved_by: list[str] = Field(default_factory=list)
    changes_requested: bool = False
    merged_by: str = ""
    notes: list[dict[str, Any]] = Field(default_factory=list)
    pipeline_log: str = ""


class MergeDecision(BaseModel):
    sender_member_id: str
