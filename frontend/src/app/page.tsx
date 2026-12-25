"use client";

import { useEffect, useState } from "react";
import {
  Bot,
  FileText,
  FolderKanban,
  GitPullRequest,
  Rocket,
  Home,
  Link2,
  Moon,
  Plus,
  Puzzle,
  Server,
  Sun,
} from "lucide-react";
import {
  api,
  type AgentConfig,
  type Member,
  type Project,
  type JiraIssue,
  type JiraMode,
  type ServerItem,
  type ThreadInfo,
  PROJECT_THREAD,
} from "@/lib/api";
import { HomeGuide } from "@/components/HomeGuide";
import { WorkspaceSetupBanner } from "@/components/WorkspaceSetupBanner";
import { JiraBoard } from "@/components/JiraBoard";
import { JiraSettings } from "@/components/JiraSettings";
import { WorkspaceView } from "@/components/WorkspaceView";
import { ServersView } from "@/components/ServersView";
import { AgentStudio } from "@/components/AgentStudio";
import { CodeView } from "@/components/CodeView";
import { DeployView } from "@/components/DeployView";
import { SpecView } from "@/components/SpecView";
import { NewProjectWizard } from "@/components/NewProjectWizard";

type ViewId = "home" | "workspace" | "board" | "spec" | "code" | "deploy" | "servers" | "studio" | "jira";

export default function PlatformPage() {
  const [dark, setDark] = useState(false);
  const [view, setView] = useState<ViewId>("home");
  const [llmConfigured, setLlmConfigured] = useState(false);

  const [projects, setProjects] = useState<Project[]>([]);
  const [projectId, setProjectId] = useState<string>("");
  const [members, setMembers] = useState<Member[]>([]);
  const [activeMemberId, setActiveMemberId] = useState<string>("");
  const [servers, setServers] = useState<ServerItem[]>([]);
  const [selectedServerId, setSelectedServerId] = useState<string>("");
  const [agents, setAgents] = useState<AgentConfig[]>([]);
  const [issues, setIssues] = useState<JiraIssue[]>([]);
  const [jiraMode, setJiraMode] = useState<JiraMode>("mock");
  const [jiraKey, setJiraKey] = useState("");
  const [jiraStatuses, setJiraStatuses] = useState<string[]>([]);
  const [jiraError, setJiraError] = useState("");
  const [threads, setThreads] = useState<ThreadInfo[]>([]);
  const [threadKey, setThreadKey] = useState<string>(PROJECT_THREAD);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string>("");
  const [creating, setCreating] = useState(false);

  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
  }, [dark]);

  async function bootstrap() {
    try {
      setLoading(true);
      const [h, projs] = await Promise.all([api.health(), api.listProjects()]);
      setLlmConfigured(h.llm_configured);
      setProjects(projs);
      if (projs.length > 0) {
        setProjectId(projs[0].id);
      }
      setError("");
    } catch (err) {
      setError(`Backend unreachable (${String(err)}). Start FastAPI on port 8000.`);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    bootstrap();
  }, []);

  async function loadProjectData(pid: string) {
    if (!pid) return;
    const [mems, srvs, ags] = await Promise.all([api.listMembers(pid), api.listServers(pid), api.listAgents(pid)]);
    setMembers(mems);
    setServers(srvs);
    setAgents(ags);

    // Keep the current persona if it is in this project; otherwise start as DEV on DEV's own server.
    const memberId = mems.some((m) => m.id === activeMemberId)
      ? activeMemberId
      : (mems.find((m) => m.role === "DEV")?.id ?? mems[0]?.id ?? "");
    setActiveMemberId(memberId);
    setSelectedServerId((cur) =>
      srvs.some((s) => s.id === cur)
        ? cur
        : (srvs.find((s) => s.owner_member_id === memberId)?.id ?? srvs.find((s) => s.scope === "personal")?.id ?? srvs[0]?.id ?? ""),
    );
    await loadJira(pid);
  }

  /** Issues come from the project's Jira; a broken connection must not take the rest of the page down. */
  async function loadJira(pid: string) {
    const [issuesRes, thr] = await Promise.allSettled([api.listIssues(pid), api.listThreads(pid)]);
    if (issuesRes.status === "fulfilled") {
      setIssues(issuesRes.value.issues);
      setJiraMode(issuesRes.value.mode);
      setJiraKey(issuesRes.value.jira_key);
      setJiraStatuses(issuesRes.value.statuses);
      setJiraError("");
    } else {
      setIssues([]);
      setJiraError(String(issuesRes.reason).replace(/^Error: /, ""));
    }
    if (thr.status === "fulfilled") setThreads(thr.value);
  }

  async function refreshThreads() {
    if (projectId) setThreads(await api.listThreads(projectId));
  }

  useEffect(() => {
    if (projectId) {
      setThreadKey(PROJECT_THREAD);
      loadProjectData(projectId).catch(console.error);
    }
  }, [projectId]);

  const activeProject = projects.find((p) => p.id === projectId);
  const activeMember = members.find((m) => m.id === activeMemberId) || members[0];
  const displayKey = jiraKey || activeProject?.jira_project_key || activeProject?.key || "";

  function openThread(key: string) {
    setThreadKey(key);
    setView("workspace");
  }
  const activeAgent = agents.find((a) => a.member_id === activeMember?.id);

  function handleRoleSelect(member: Member) {
    setActiveMemberId(member.id);
    const personal = servers.find((s) => s.owner_member_id === member.id);
    if (personal) setSelectedServerId(personal.id);
  }

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center text-sm text-[var(--text-muted)]">
        Loading Jarvis Engineering Platform...
      </div>
    );
  }

  if (error || !activeProject || !activeMember) {
    return (
      <div className="min-h-screen flex items-center justify-center p-6">
        <div className="max-w-md rounded-xl border border-[var(--border)] bg-[var(--surface)] p-6 text-center space-y-3">
          <div className="font-bold text-base">Connection Needed</div>
          <p className="text-xs text-[var(--text-muted)]">{error || "No project initialized."}</p>
          <button
            onClick={bootstrap}
            className="rounded-lg bg-[var(--accent)] text-white px-4 py-2 text-xs font-semibold cursor-pointer"
          >
            Retry
          </button>
        </div>
      </div>
    );
  }

  const hasRepo = activeProject.git_mode !== "none"; // a product-verification project tests a link, no repository
  const allNavItems: { id: ViewId; label: string; icon: React.ReactNode; badge?: string }[] = [
    { id: "home", label: "Start Here", icon: <Home className="w-4 h-4" /> },
    { id: "board", label: "Jira Board", icon: <FolderKanban className="w-4 h-4" />, badge: jiraError ? "!" : String(issues.length) },
    { id: "workspace", label: "Workspace", icon: <Bot className="w-4 h-4" />, badge: displayKey },
    { id: "spec", label: "Specification", icon: <FileText className="w-4 h-4" /> },
    { id: "code", label: "Code & Reviews", icon: <GitPullRequest className="w-4 h-4" /> },
    { id: "deploy", label: "Deployments", icon: <Rocket className="w-4 h-4" /> },
    { id: "servers", label: "Servers & Envs", icon: <Server className="w-4 h-4" />, badge: String(servers.length) },
    { id: "studio", label: "My Agent & MCPs", icon: <Puzzle className="w-4 h-4" /> },
    { id: "jira", label: "Jira Connection", icon: <Link2 className="w-4 h-4" />, badge: jiraMode === "mock" ? "mock" : undefined },
  ];
  const navItems = allNavItems.filter((i) => hasRepo || !["spec", "code", "deploy"].includes(i.id));
  const projectEnvs = servers.filter((s) => s.scope === "project_env");
  const shown: ViewId = navItems.some((i) => i.id === view) ? view : "home";

  return (
    <div className="h-screen flex flex-col overflow-hidden">
      {/* Top Bar */}
      <header className="h-14 border-b border-[var(--border)] bg-[var(--surface)] px-4 flex items-center justify-between gap-3 shrink-0">
        <div className="flex items-center gap-3">
          <div className="w-8 h-8 rounded-lg bg-gradient-to-br from-blue-600 to-violet-600 text-white font-extrabold flex items-center justify-center text-sm">
            J
          </div>
          <span className="font-bold text-sm hidden sm:inline">Jarvis Platform</span>
          <select
            value={projectId}
            onChange={(e) => setProjectId(e.target.value)}
            className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-2.5 py-1.5 text-xs font-semibold"
          >
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                Project: {p.name}
              </option>
            ))}
          </select>
          <button
            onClick={() => setCreating(true)}
            title="Create a project from a template"
            className="inline-flex items-center gap-1 rounded-lg border border-[var(--border)] bg-[var(--bg)] px-2.5 py-1.5 text-xs font-semibold hover:border-[var(--accent)] cursor-pointer"
          >
            <Plus className="w-3.5 h-3.5" /> New project
          </button>
        </div>

        {/* Role Switcher */}
        <div className="flex items-center gap-1 bg-[var(--surface-subtle)] p-1 rounded-lg border border-[var(--border)] overflow-x-auto">
          {members.map((m) => (
            <button
              key={m.id}
              onClick={() => handleRoleSelect(m)}
              title={`Switch persona to ${m.name} (${m.role})`}
              className={`px-2.5 py-1 rounded-md text-xs font-bold transition cursor-pointer ${
                activeMember.id === m.id
                  ? "bg-[var(--accent)] text-white shadow-xs"
                  : "text-[var(--text-muted)] hover:text-[var(--text)]"
              }`}
            >
              {m.role}
            </button>
          ))}
        </div>

        <button
          onClick={() => setDark((d) => !d)}
          className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-1.5 text-xs font-semibold hover:border-[var(--accent)] cursor-pointer"
        >
          {dark ? <Sun className="w-3.5 h-3.5" /> : <Moon className="w-3.5 h-3.5" />}
          {dark ? "Light" : "Dark"}
        </button>
      </header>

      {/* Body */}
      <div className="flex-1 flex overflow-hidden">
        {/* Sidebar */}
        <aside className="w-56 border-r border-[var(--border)] bg-[var(--surface)] p-3 flex flex-col gap-1 shrink-0">
          {navItems.map((item) => (
            <button
              key={item.id}
              onClick={() => setView(item.id)}
              className={`w-full flex items-center justify-between px-3 py-2 rounded-lg text-xs font-semibold transition cursor-pointer ${
                view === item.id
                  ? "bg-[var(--accent-soft)] text-[var(--accent)]"
                  : "text-[var(--text-muted)] hover:bg-[var(--surface-subtle)] hover:text-[var(--text)]"
              }`}
            >
              <span className="flex items-center gap-2.5">
                {item.icon}
                {item.label}
              </span>
              {item.badge && (
                <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-[var(--surface-subtle)] text-[var(--text-muted)]">
                  {item.badge}
                </span>
              )}
            </button>
          ))}

          {!hasRepo && (
            <div className="mt-auto rounded-xl border border-[var(--border)] bg-[var(--surface-subtle)]/70 p-3 space-y-1">
              <div className="text-[10px] font-bold uppercase tracking-wider text-[var(--text-muted)]">Product under test</div>
              <a href={activeProject.target_url} target="_blank" rel="noreferrer" className="block text-[11px] font-mono break-all hover:text-[var(--accent)]">
                {activeProject.target_url}
              </a>
              <div className="text-[10px] text-[var(--text-muted)]">Scope: {activeProject.scope.join(", ")}</div>
            </div>
          )}
          {projectEnvs.length > 0 && (
          <div className="mt-auto rounded-xl border border-[var(--border)] bg-[var(--surface-subtle)]/70 p-3 space-y-1.5">
            <div className="text-[10px] font-bold uppercase tracking-wider text-[var(--text-muted)]">
              {projectEnvs.length} Project Envs
            </div>
            {projectEnvs
              .map((s) => (
                <button
                  key={s.id}
                  onClick={() => {
                    setSelectedServerId(s.id);
                    setView("workspace");
                  }}
                  className="w-full flex items-center justify-between text-[11px] hover:text-[var(--accent)] cursor-pointer"
                >
                  <span className="font-semibold uppercase">{s.env_tier}</span>
                  <span className="font-mono text-[10px] text-[var(--text-muted)]">{s.host}</span>
                </button>
              ))}
          </div>
          )}
        </aside>

        {/* Main Content */}
        <main className="flex-1 overflow-y-auto bg-[var(--bg)]">
          {projectId && <WorkspaceSetupBanner projectId={projectId} />}
          {shown === "home" && (
            <HomeGuide
              project={activeProject}
              activeMember={activeMember}
              issues={issues}
              jiraKey={displayKey}
              jiraMode={jiraMode}
              servers={servers}
              llmConfigured={llmConfigured}
              onNavigate={setView}
              onOpenThread={openThread}
            />
          )}

          {shown === "board" && (
            <JiraBoard
              projectId={activeProject.id}
              jiraKey={displayKey}
              mode={jiraMode}
              issues={issues}
              statuses={jiraStatuses}
              threads={threads}
              error={jiraError}
              onRefresh={() => loadJira(activeProject.id)}
              onOpenThread={openThread}
              onOpenSettings={() => setView("jira")}
            />
          )}

          {shown === "workspace" && (
            <WorkspaceView
              project={activeProject}
              jiraKey={displayKey}
              issues={issues}
              threads={threads}
              threadKey={threadKey}
              onSelectThread={setThreadKey}
              activeMember={activeMember}
              servers={servers}
              selectedServerId={selectedServerId}
              onSelectServer={setSelectedServerId}
              onIssueUpdated={(updated) =>
                setIssues((prev) => prev.map((i) => (i.key === updated.key ? updated : i)))
              }
              onThreadsChanged={() => refreshThreads().catch(console.error)}
              onIssuesChanged={() => loadJira(activeProject.id).catch(console.error)}
            />
          )}

          {shown === "deploy" && <DeployView project={activeProject} member={activeMember} />}

          {shown === "spec" && <SpecView project={activeProject} activeMember={activeMember} />}

          {shown === "code" && (
            <CodeView
              project={activeProject}
              activeMember={activeMember}
              onOpenThread={openThread}
              onChanged={() => {
                refreshThreads().catch(console.error);
                loadJira(activeProject.id).catch(console.error);
              }}
            />
          )}

          {shown === "jira" && (
            <JiraSettings
              project={activeProject}
              onSaved={() => {
                loadJira(activeProject.id).catch(console.error);
                api.listProjects().then(setProjects).catch(console.error);
              }}
            />
          )}

          {shown === "servers" && (
            <ServersView
              projectId={activeProject.id}
              ownerId={activeMember.id}
              servers={servers}
              onRefresh={() => loadProjectData(activeProject.id)}
              onOpenTerminal={(sid) => {
                setSelectedServerId(sid);
                setView("workspace");
              }}
            />
          )}

          {shown === "studio" && (
            <AgentStudio
              project={activeProject}
              activeMember={activeMember}
              agentConfig={activeAgent}
              servers={servers}
              onAgentSaved={() => loadProjectData(activeProject.id)}
            />
          )}
        </main>
      </div>

      {creating && (
        <NewProjectWizard
          onClose={() => setCreating(false)}
          onCreated={async (p) => {
            setCreating(false);
            setProjects(await api.listProjects());
            setProjectId(p.id);
            setView("home");
          }}
        />
      )}
    </div>
  );
}
