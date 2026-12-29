export type RoleType = "PO" | "PM" | "BA" | "DEV" | "REVIEWER" | "TESTER" | "DEVOPS" | "PENTEST" | "TECH_LEAD" | "ORCHESTRATOR";
export type GitMode = "gitlab" | "none"; // the repository is in GitLab, or there is none (product verification)
export type JiraMode = "mock" | "cloud" | "server";
export const PROJECT_THREAD = "_project";
// Agents run only in sandboxes; older rows may still say local / ssh / docker and run nothing.
export type ExecMode = "sandbox" | "local" | "ssh" | "docker";

export interface Project {
  id: string;
  name: string;
  key: string;
  description: string;
  created_at: string;
  jira_mode: JiraMode;
  jira_project_key: string;
  git_mode: GitMode;
  template: string; // "" for projects made before templates
  target_url: string; // product verification: the product under test
  scope: string[]; // product verification: the hosts agents may reach
}

export interface TemplateField {
  key: string;
  label: string;
  kind: "text" | "url" | "secret";
  required: boolean;
  default: string; // may contain {key} / {KEY}: the project key
  placeholder: string;
  help: string;
  cd_only?: boolean; // pipeline fields that matter only when a CD tool is picked
  skip_when?: Record<string, string>; // slot -> provider: not asked when that provider is picked (the platform fills it in)
}

/** One environment of a new project's pipeline, as the creation form sends it. */
export interface EnvDraft {
  name: string;
  auto_deploy: boolean; // deployed by CI after each merge
  promote_from: string; // otherwise: released from this environment
  qa: boolean;
  protected: boolean;
  approver_roles: RoleType[];
  replicas: number;
}

export interface TemplateProvider {
  id: string;
  label: string;
  type: "builtin" | "mcp";
  fields: TemplateField[];
  help?: string;
  requires?: Record<string, string>; // slot id -> provider id that must be chosen there
  roles?: RoleType[]; // MCP tools: the agents that get it
  mcp_name?: string; // ...and the MCP server's name ("{name}": the provider's "name" field)
  read_only?: boolean; // the agents may call its read tools only
  mcp_tools?: string[]; // the tools the agents may call; [] = all the server lists
  environments?: EnvDraft[]; // CD: the pipeline a new project starts with
  env_help?: string; // CD: what each environment becomes with this tool
  replicas?: boolean; // CD: false when an environment is one container (Docker)
}

export interface TemplateSlot {
  id: string;
  label: string;
  required: boolean;
  default?: string; // provider picked on the form at first (an optional slot)
  providers: TemplateProvider[];
}

export interface ProjectTemplate {
  id: string;
  name: string;
  description: string;
  fields: TemplateField[];
  slots: TemplateSlot[];
  agents: { role: RoleType; title: string; default: boolean; required: boolean }[];
  people: { role: RoleType; title: string; maintainer?: boolean }[];
  pipeline?: { requires: Record<string, string>; fields: TemplateField[] }; // Dev: the generated CI/CD pipeline
}

export interface PipelinePreview {
  files: { path: string; repo: string; content: string; if_missing?: boolean }[];
  jobs: { name: string; what: string; file: string }[];
  ci?: "builtin" | "jenkins"; // builtin: the platform's own CI (no Jenkinsfiles, no jobs)
  credential?: string;
  branch?: string;
  error: string | null;
}

export interface ToolCheck {
  name: string;
  ok: boolean;
  detail: string;
}

export type SetupStepState = "pending" | "running" | "done" | "failed" | "skipped";

export interface SetupStatus {
  state: "none" | "running" | "done" | "failed";
  steps: { id: string; label: string; state: SetupStepState; detail: string; link: string }[];
  todo: { key: string; text: string; link: string }[];
}

export interface ProjectFromTemplate {
  template: string;
  name: string;
  key: string;
  description: string;
  fields: Record<string, string>;
  slots: Record<string, { provider: string; values: Record<string, string>; environments?: EnvDraft[] }>;
  agents: { role: RoleType; owner: string; email: string }[];
  people: Record<string, { name: string; email: string }>;
  pipeline?: { values: Record<string, string>; files: Record<string, string> };
}

export interface ProjectTool {
  id: string;
  slot: string;
  provider: string;
  kind: "builtin" | "mcp";
  name: string;
  category: string;
  description: string;
  url: string;
  roles: RoleType[];
  config: Record<string, string>;
  has_credentials: boolean;
  discovered_tools: string[];
  allowed_tools: string[];
  blocked_tools: string[];
}

export interface Member {
  id: string;
  project_id: string;
  name: string;
  email: string;
  role: RoleType;
  is_maintainer: boolean;
}

export interface ServerItem {
  id: string;
  project_id: string;
  name: string;
  scope: "project_env" | "personal";
  env_tier: "dev" | "test" | "staging" | "production" | "personal";
  owner_member_id: string | null;
  exec_mode: ExecMode;
  host: string;
  port: number;
  username: string;
  ssh_key_path: string;
  docker_container: string;
  work_dir: string;
  runtime_stack: string;
  read_only: boolean;
  status: string;
}

export interface ExecResult {
  server_id: string;
  server_name: string;
  exec_mode: ExecMode;
  command: string;
  exit_code: number;
  stdout: string;
  stderr: string;
  duration_ms: number;
  blocked: boolean;
}

export interface AgentConfig {
  id: string;
  project_id: string;
  member_id: string;
  role: RoleType;
  display_name: string;
  model: string;
  system_prompt: string;
  default_server_id: string | null;
}

export interface McpServer {
  id: string;
  member_id: string;
  name: string;
  category: string;
  transport: string;
  url: string;
  description: string;
  enabled: boolean;
  headers: Record<string, string>; // values are masked by the server
  discovered_tools: string[];
  allowed_tools: string[]; // empty: every discovered tool
}

export interface McpAuth {
  type: "basic" | "bearer" | "query" | "none";
  username?: string;
  token?: string;
  param?: string; // query: the URL parameter that carries the token (Penpot MCP: userToken)
}

export interface SpecTree {
  ref: string;
  refs: { name: string; label: string; iid: number | null }[];
  dir: string;
  files: string[];
}

export interface ReleaseApproval {
  id: string;
  env: string;
  version: string;
  member_id: string;
  member_name: string;
  created_at: string;
  expires_at: string;
}

export interface EnvSettings {
  promote_from: string; // "" = deployed by CI after every merge
  auto_deploy: boolean;
  qa: boolean;
  protected: boolean;
  approver_roles: RoleType[];
  replicas: number;
}

export interface DeployEnv extends EnvSettings {
  name: string;
  url: string;
  node_port: number | null;
  position: number;
  ok: boolean;
  version: string; // what /health says it runs
  target_version: string; // what Git asks it to run
  ready_version: string; // the source's version, when it differs: waiting to be released
  approval: ReleaseApproval | null;
  detail: string;
  // Docker as CD: what the platform's deployer did with this environment's container
  runtime?: { state: "running" | "waiting" | "error" | "restarting"; detail: string; at: string } | null;
}

export interface DeployBuild {
  job: string;
  number: number;
  name: string;
  result: string; // SUCCESS | FAILURE | RUNNING | ...
  timestamp: number | null;
  duration_ms: number | null;
  url: string;
  detail?: string; // the platform's own CI: what happened
}

export interface PlatformBuild {
  id: string;
  number: number;
  kind: "mr" | "ci" | "release";
  title: string;
  state: string;
  detail: string;
  log: string;
}

export interface DeployStatus {
  configured: boolean;
  jenkins_url?: string;
  argocd_url?: string;
  cd?: "argocd" | "docker" | "";
  ci?: "builtin" | "jenkins";
  ci_job?: string;
  promote_job?: string;
  manager_roles?: RoleType[];
  envs: DeployEnv[];
  builds: DeployBuild[];
}

export interface JiraIssue {
  key: string;
  summary: string;
  description: string;
  status: string;
  status_category: "todo" | "in_progress" | "done";
  issue_type: string;
  priority: string;
  assignee: string;
  url: string;
  updated: string;
  comments: { author: string; body: string; created_at: string }[];
}

export interface JiraConfig {
  jira_mode: JiraMode;
  jira_base_url: string;
  jira_email: string;
  jira_project_key: string;
  has_token: boolean;
  status_map: Partial<Record<RoleType, string>>;
}

export interface PendingHandoff {
  role: RoleType;
  summary: string;
  from_role: RoleType;
  from_name: string;
  reason: string;
}

export interface ThreadInfo {
  thread_key: string;
  active_role: RoleType;
  updated_at: string;
  pending_handoff: PendingHandoff | null;
  /** the ticket orchestrator's state, "" when it never ran */
  orchestration: "" | Orchestration["state"];
}

/** The ticket's orchestrator: an agent that delegates to the role agents and sleeps until an event. */
export interface Orchestration {
  thread_key: string;
  state: "running" | "waiting" | "done" | "blocked" | "stopped";
  waiting: { event?: "ci" | "merge" | "deploy" | "human"; mr_iid?: number; environment?: string; version?: string; question?: string };
  turns: number;
  delegations: number;
  started_by: string;
  summary: string;
  started_at: string;
  updated_at: string;
}

export interface ThreadTurnResult {
  messages: ThreadMessage[];
  switched_server_id: string | null;
  active_role: RoleType;
  issue: JiraIssue | null;
  pending_handoff: PendingHandoff | null;
  llm_mode: string;
}

export interface ToolCallRecord {
  tool: string;
  summary: string;
  output: string;
  ok: boolean;
  images?: string[]; // screenshots the tool returned
}

export interface ThreadMessage {
  id: string;
  thread_key: string;
  sender_type: "human" | "agent" | "system";
  sender_name: string;
  role: RoleType;
  content: string;
  tool_calls: ToolCallRecord[];
  target_server_id: string | null;
  created_at: string;
  thinking?: string; // the agent's thinking during the turn (folded away under the message)
}

/** One agent turn going on in a thread, as GET …/threads/{key}/live streams it (backend services/live.py). */
export type LiveItem =
  | { kind: "text"; text: string } // what the model wrote in one call, growing token by token
  | { kind: "thinking"; text: string } // the model's thinking (a field of its own or <think> tags)
  | { kind: "tool"; tool: string; hint: string; running: boolean; summary?: string; ok?: boolean; output?: string;
      images?: string[] };

export interface LiveRun {
  run: string;
  role: RoleType;
  name: string;
  started: number; // epoch seconds
  items: LiveItem[];
  ended?: boolean; // the turn ended; its saved message is on its way
}

export type LiveEvent =
  | { type: "snapshot"; runs: LiveRun[] }
  | ({ type: "run_start" } & LiveRun)
  | { type: "model_start"; run: string }
  | { type: "text"; run: string; delta: string }
  | { type: "thinking"; run: string; delta: string }
  | { type: "rethink"; run: string } // the text since the last tool call was thinking
  | { type: "step_start"; run: string; tool: string; hint: string }
  | { type: "step"; run: string; tool: string; summary: string; ok: boolean; output: string; images: string[] }
  | { type: "run_end"; run: string; role: RoleType; error: string }
  | { type: "message"; message: ThreadMessage };

export interface CodeConfig {
  git_mode: GitMode | "local"; // "local": made before Platform git was removed, no longer works
  git_base_url: string;
  git_project_path: string;
  git_default_branch: string;
  has_token: boolean;
  remote_url: string;
  web_url: string;
}

export interface MergeRequest {
  iid: number;
  title: string;
  description: string;
  source_branch: string;
  target_branch: string;
  state: "opened" | "merged" | "closed";
  author: string;
  issue_key: string;
  url: string;
  sha: string;
  pipeline: "none" | "running" | "success" | "failed";
  approved_by: string[];
  changes_requested: boolean;
  merged_by: string;
  notes: { author: string; body: string; kind: string; created_at: string }[];
  pipeline_log: string;
}

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
  });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(detail || `HTTP ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  health: () => req<{ status: string; llm_configured: boolean; llm_model: string }>("/api/health"),

  listProjects: () => req<Project[]>("/api/projects"),
  listTemplates: () => req<ProjectTemplate[]>("/api/projects/templates"),
  createFromTemplate: (body: ProjectFromTemplate) =>
    req<Project>("/api/projects/from-template", { method: "POST", body: JSON.stringify(body) }),
  listProjectTools: (projectId: string) => req<ProjectTool[]>(`/api/projects/${projectId}/tools`),
  setToolCredentials: (projectId: string, toolId: string, values: Record<string, string>) =>
    req<ProjectTool>(`/api/projects/${projectId}/tools/${toolId}/credentials`, {
      method: "PUT",
      body: JSON.stringify({ values }),
    }),
  setupStatus: (projectId: string) => req<SetupStatus>(`/api/projects/${projectId}/setup`),
  retrySetupStep: (projectId: string, step: string) =>
    req<SetupStatus>(`/api/projects/${projectId}/setup/${step}/retry`, { method: "POST" }),
  getBuild: (projectId: string, number: number) =>
    req<PlatformBuild>(`/api/projects/${projectId}/deploy/builds/${number}`),
  previewPipeline: (body: ProjectFromTemplate) =>
    req<PipelinePreview>("/api/projects/pipeline-preview", { method: "POST", body: JSON.stringify(body) }),
  checkTools: (body: ProjectFromTemplate) =>
    req<{ checks: ToolCheck[] }>("/api/projects/check-tools", { method: "POST", body: JSON.stringify(body) }),
  discoverTool: (projectId: string, toolId: string) =>
    req<{ ok: boolean; tools: string[]; detail: string }>(`/api/projects/${projectId}/tools/${toolId}/discover`, {
      method: "POST",
    }),

  listMembers: (projectId: string) => req<Member[]>(`/api/projects/${projectId}/members`),
  addMember: (projectId: string, body: { name: string; email: string; role: RoleType }) =>
    req<Member>(`/api/projects/${projectId}/members`, { method: "POST", body: JSON.stringify(body) }),

  listServers: (projectId: string) => req<ServerItem[]>(`/api/servers?project_id=${projectId}`),
  createServer: (body: { project_id: string; name: string; owner_member_id: string; work_dir?: string }) =>
    req<ServerItem>("/api/servers", { method: "POST", body: JSON.stringify(body) }),
  updateServer: (serverId: string, body: Partial<ServerItem>) =>
    req<ServerItem>(`/api/servers/${serverId}`, { method: "PATCH", body: JSON.stringify(body) }),
  testServer: (serverId: string) => req<ExecResult>(`/api/servers/${serverId}/test`, { method: "POST" }),
  listPorts: (serverId: string) =>
    req<{ ports: { port: number; loopback: boolean }[] }>(`/api/servers/${serverId}/ports`),
  openPreview: (serverId: string, senderMemberId: string, port: number) =>
    req<{ url: string; origin: string }>(`/api/servers/${serverId}/preview`, {
      method: "POST",
      body: JSON.stringify({ sender_member_id: senderMemberId, port }),
    }),
  execServer: (serverId: string, command: string) =>
    req<ExecResult>(`/api/servers/${serverId}/exec`, { method: "POST", body: JSON.stringify({ command }) }),
  listFiles: (serverId: string) =>
    req<{ server_id: string; files: { path: string; is_dir: boolean; size: number }[] }>(`/api/servers/${serverId}/files`),
  readFile: (serverId: string, path: string) =>
    req<{ path: string; content: string }>(`/api/servers/${serverId}/files/read`, {
      method: "POST",
      body: JSON.stringify({ path }),
    }),
  writeFile: (serverId: string, path: string, content: string) =>
    req<{ ok: boolean; message: string }>(`/api/servers/${serverId}/files/write`, {
      method: "POST",
      body: JSON.stringify({ path, content }),
    }),

  listAgents: (projectId: string) => req<AgentConfig[]>(`/api/agents?project_id=${projectId}`),
  updateAgent: (agentId: string, body: Partial<AgentConfig>) =>
    req<AgentConfig>(`/api/agents/${agentId}`, { method: "PATCH", body: JSON.stringify(body) }),

  listMcps: (memberId: string) => req<McpServer[]>(`/api/mcps?member_id=${memberId}`),
  createMcp: (body: { member_id: string; name: string; category: string; url: string; description: string; enabled: boolean }) =>
    req<McpServer>("/api/mcps", { method: "POST", body: JSON.stringify(body) }),
  updateMcp: (mcpId: string, body: Partial<McpServer> & { auth?: McpAuth }) =>
    req<McpServer>(`/api/mcps/${mcpId}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteMcp: (mcpId: string) => req<{ deleted: boolean }>(`/api/mcps/${mcpId}`, { method: "DELETE" }),
  discoverMcp: (mcpId: string) =>
    req<{ ok: boolean; tools: string[]; detail: string }>(`/api/mcps/${mcpId}/discover`, { method: "POST" }),

  getJira: (projectId: string) => req<JiraConfig>(`/api/projects/${projectId}/jira`),
  updateJira: (projectId: string, body: Partial<Omit<JiraConfig, "has_token">> & { jira_api_token?: string }) =>
    req<JiraConfig>(`/api/projects/${projectId}/jira`, { method: "PUT", body: JSON.stringify(body) }),
  testJira: (projectId: string) =>
    req<{ ok: boolean; detail: string }>(`/api/projects/${projectId}/jira/test`, { method: "POST" }),

  listIssues: (projectId: string) =>
    req<{ mode: JiraMode; jira_key: string; statuses: string[]; issues: JiraIssue[] }>(`/api/projects/${projectId}/issues`),
  getIssue: (projectId: string, key: string) => req<JiraIssue>(`/api/projects/${projectId}/issues/${key}`),
  createIssue: (projectId: string, body: { summary: string; description: string }) =>
    req<JiraIssue>(`/api/projects/${projectId}/issues`, { method: "POST", body: JSON.stringify(body) }),
  listTransitions: (projectId: string, key: string) =>
    req<{ statuses: string[] }>(`/api/projects/${projectId}/issues/${key}/transitions`),
  transitionIssue: (projectId: string, key: string, status: string) =>
    req<JiraIssue>(`/api/projects/${projectId}/issues/${key}/transition`, {
      method: "POST",
      body: JSON.stringify({ status }),
    }),

  listThreads: (projectId: string) => req<ThreadInfo[]>(`/api/projects/${projectId}/threads`),
  /** Server-sent events of the thread (EventSource reconnects by itself; each connection starts with a snapshot). */
  threadLiveUrl: (projectId: string, threadKey: string) => `/api/projects/${projectId}/threads/${threadKey}/live`,
  listThreadMessages: (projectId: string, threadKey: string) =>
    req<ThreadMessage[]>(`/api/projects/${projectId}/threads/${threadKey}/messages`),
  chatThread: (projectId: string, threadKey: string, body: { sender_member_id: string; message: string; target_server_id: string | null }) =>
    req<ThreadTurnResult>(`/api/projects/${projectId}/threads/${threadKey}/chat`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getOrchestrator: (projectId: string, threadKey: string) =>
    req<Orchestration>(`/api/projects/${projectId}/threads/${threadKey}/orchestrator`),
  startOrchestrator: (projectId: string, threadKey: string, senderMemberId: string) =>
    req<Orchestration>(`/api/projects/${projectId}/threads/${threadKey}/orchestrator`, {
      method: "POST",
      body: JSON.stringify({ sender_member_id: senderMemberId }),
    }),
  stopOrchestrator: (projectId: string, threadKey: string, senderMemberId: string) =>
    req<Orchestration>(`/api/projects/${projectId}/threads/${threadKey}/orchestrator/stop`, {
      method: "POST",
      body: JSON.stringify({ sender_member_id: senderMemberId }),
    }),
  approveHandoff: (projectId: string, threadKey: string, senderMemberId: string) =>
    req<ThreadTurnResult>(`/api/projects/${projectId}/threads/${threadKey}/handoff/approve`, {
      method: "POST",
      body: JSON.stringify({ sender_member_id: senderMemberId }),
    }),
  getCode: (projectId: string) => req<CodeConfig>(`/api/projects/${projectId}/code`),
  getSpec: (projectId: string, ref = "") =>
    req<SpecTree>(`/api/projects/${projectId}/spec?ref=${encodeURIComponent(ref)}`),
  getSpecFile: (projectId: string, path: string, ref = "") =>
    req<{ path: string; ref: string; content: string }>(
      `/api/projects/${projectId}/spec/file?path=${encodeURIComponent(path)}&ref=${encodeURIComponent(ref)}`,
    ),
  getDeploy: (projectId: string) => req<DeployStatus>(`/api/projects/${projectId}/deploy`),
  addEnvironment: (projectId: string, memberId: string, body: Partial<EnvSettings> & { name: string }) =>
    req<{ environment: DeployEnv; gitops_commit: string; version: string }>(
      `/api/projects/${projectId}/deploy/environments`,
      { method: "POST", body: JSON.stringify({ ...body, member_id: memberId }) }),
  updateEnvironment: (projectId: string, memberId: string, name: string, body: Partial<EnvSettings>) =>
    req<{ environment: DeployEnv; gitops_commit: string }>(
      `/api/projects/${projectId}/deploy/environments/${encodeURIComponent(name)}`,
      { method: "PATCH", body: JSON.stringify({ ...body, member_id: memberId }) }),
  removeEnvironment: (projectId: string, memberId: string, name: string) =>
    req<{ removed: string; gitops_commit: string }>(
      `/api/projects/${projectId}/deploy/environments/${encodeURIComponent(name)}?member_id=${encodeURIComponent(memberId)}`,
      { method: "DELETE" }),
  approveRelease: (projectId: string, memberId: string, name: string) =>
    req<ReleaseApproval>(`/api/projects/${projectId}/deploy/environments/${encodeURIComponent(name)}/approve`,
      { method: "POST", body: JSON.stringify({ member_id: memberId }) }),
  revokeApproval: (projectId: string, memberId: string, name: string) =>
    req<{ revoked: string }>(
      `/api/projects/${projectId}/deploy/environments/${encodeURIComponent(name)}/approve?member_id=${encodeURIComponent(memberId)}`,
      { method: "DELETE" }),
  updateCode: (projectId: string, body: Partial<Omit<CodeConfig, "has_token" | "remote_url" | "web_url">> & { git_token?: string }) =>
    req<CodeConfig>(`/api/projects/${projectId}/code`, { method: "PUT", body: JSON.stringify(body) }),
  testCode: (projectId: string) =>
    req<{ ok: boolean; detail: string }>(`/api/projects/${projectId}/code/test`, { method: "POST" }),
  setupCode: (projectId: string) =>
    req<{ ok: boolean; report: string[] }>(`/api/projects/${projectId}/code/setup`, { method: "POST" }),
  listMrs: (projectId: string, state = "all") => req<MergeRequest[]>(`/api/projects/${projectId}/code/mrs?state=${state}`),
  getMr: (projectId: string, iid: number) => req<MergeRequest>(`/api/projects/${projectId}/code/mrs/${iid}`),
  getMrDiff: (projectId: string, iid: number) => req<{ diff: string }>(`/api/projects/${projectId}/code/mrs/${iid}/diff`),

  dismissHandoff: (projectId: string, threadKey: string, senderMemberId: string) =>
    req<ThreadTurnResult>(`/api/projects/${projectId}/threads/${threadKey}/handoff/dismiss`, {
      method: "POST",
      body: JSON.stringify({ sender_member_id: senderMemberId }),
    }),
};
