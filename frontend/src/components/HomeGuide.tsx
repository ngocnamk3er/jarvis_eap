"use client";

import { ArrowRight, Bot, FolderKanban, Puzzle, Server, Terminal } from "lucide-react";
import type { JiraIssue, JiraMode, Member, Project, ServerItem } from "@/lib/api";

interface Props {
  project: Project;
  activeMember: Member;
  issues: JiraIssue[];
  jiraKey: string;
  jiraMode: JiraMode;
  servers: ServerItem[];
  llmConfigured: boolean;
  onNavigate: (view: "home" | "workspace" | "board" | "servers" | "studio" | "jira") => void;
  onOpenThread: (key: string) => void;
}

export function HomeGuide({
  project,
  activeMember,
  issues,
  jiraKey,
  jiraMode,
  servers,
  llmConfigured,
  onNavigate,
  onOpenThread,
}: Props) {
  const projectEnvs = servers.filter((s) => s.scope === "project_env");
  const personalSrv = servers.find((s) => s.owner_member_id === activeMember.id) || servers.find((s) => s.scope === "personal");

  return (
    <div className="p-6 max-w-6xl mx-auto space-y-6">
      {/* Hero Banner */}
      <div className="rounded-2xl border border-[var(--border)] bg-[var(--surface)] p-6 shadow-sm">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5">
            <div className="inline-flex items-center gap-2 rounded-full bg-[var(--accent-soft)] px-3 py-1 text-xs font-semibold text-[var(--accent)]">
              Welcome, {activeMember.name} ({activeMember.role})
            </div>
            <h1 className="text-2xl font-bold tracking-tight">
              {project.name} — Agent-Native Engineering Platform
            </h1>
            <p className="text-sm text-[var(--text-muted)] max-w-2xl">
              Work on Jira tickets with your role-specific AI Agent (PO, PM, BA, Dev, Tester, DevOps) connected
              directly to real Linux / Docker / Kubernetes servers — no local laptop coding needed.
            </p>
          </div>
          <div className="flex flex-col items-end gap-1.5 text-xs">
            <span className={`px-2.5 py-1 rounded-full font-semibold ${llmConfigured ? "bg-emerald-500/15 text-emerald-600 dark:text-emerald-400" : "bg-amber-500/15 text-amber-700 dark:text-amber-300"}`}>
              {llmConfigured ? "● Live LLM Connected" : "● Built-in Tool Mode (Real Server Exec Active)"}
            </span>
            {personalSrv && (
              <span className="text-[var(--text-muted)]">
                Your Personal Server: <code className="font-mono font-semibold">{personalSrv.name}</code> ({personalSrv.exec_mode})
              </span>
            )}
          </div>
        </div>
      </div>

      {/* 3 Simple Steps */}
      <div>
        <h2 className="text-sm font-bold uppercase tracking-wider text-[var(--text-muted)] mb-3">
          How to use this platform in 3 simple steps
        </h2>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          <button
            onClick={() => onNavigate("jira")}
            className="text-left rounded-xl border border-[var(--border)] bg-[var(--surface)] p-5 hover:border-[var(--accent)] transition shadow-sm group"
          >
            <div className="flex items-center justify-between mb-3">
              <span className="w-9 h-9 rounded-lg bg-purple-500/15 text-purple-600 dark:text-purple-400 flex items-center justify-center">
                <Puzzle className="w-5 h-5" />
              </span>
              <span className="text-xs font-bold text-[var(--text-muted)]">STEP 1</span>
            </div>
            <h3 className="font-bold text-base mb-1 flex items-center justify-between">
              Link the Project to Jira
              <ArrowRight className="w-4 h-4 text-[var(--text-muted)] group-hover:text-[var(--accent)] transition" />
            </h3>
            <p className="text-xs text-[var(--text-muted)] leading-relaxed">
              This project works on Jira project <code>{jiraKey}</code>{jiraMode === "mock" ? " (mock — connect a real Jira Cloud or Server here)" : ""}. Board, ticket threads and agents all read and update it. Per-role MCPs (GitHub, Figma, Playwright...) are under My Agent &amp; MCPs.
            </p>
          </button>

          <button
            onClick={() => onNavigate("workspace")}
            className="text-left rounded-xl border border-[var(--border)] bg-[var(--surface)] p-5 hover:border-[var(--accent)] transition shadow-sm group"
          >
            <div className="flex items-center justify-between mb-3">
              <span className="w-9 h-9 rounded-lg bg-blue-500/15 text-blue-600 dark:text-blue-400 flex items-center justify-center">
                <FolderKanban className="w-5 h-5" />
              </span>
              <span className="text-xs font-bold text-[var(--text-muted)]">STEP 2</span>
            </div>
            <h3 className="font-bold text-base mb-1 flex items-center justify-between">
              Work in the Project Workspace
              <ArrowRight className="w-4 h-4 text-[var(--text-muted)] group-hover:text-[var(--accent)] transition" />
            </h3>
            <p className="text-xs text-[var(--text-muted)] leading-relaxed">
              One workspace per project: a thread per Jira ticket plus a project thread. Chat with your agent, run real commands on the project&apos;s servers, and tag <code>@tester</code> or <code>@devops</code> to hand off — the ticket moves in Jira.
            </p>
          </button>

          <button
            onClick={() => onNavigate("servers")}
            className="text-left rounded-xl border border-[var(--border)] bg-[var(--surface)] p-5 hover:border-[var(--accent)] transition shadow-sm group"
          >
            <div className="flex items-center justify-between mb-3">
              <span className="w-9 h-9 rounded-lg bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 flex items-center justify-center">
                <Server className="w-5 h-5" />
              </span>
              <span className="text-xs font-bold text-[var(--text-muted)]">STEP 3</span>
            </div>
            <h3 className="font-bold text-base mb-1 flex items-center justify-between">
              Connect Real SSH / K8s Servers
              <ArrowRight className="w-4 h-4 text-[var(--text-muted)] group-hover:text-[var(--accent)] transition" />
            </h3>
            <p className="text-xs text-[var(--text-muted)] leading-relaxed">
              Manage the 4 project environments (DEV, TEST, STAGING, PROD) plus personal employee servers. Point any server to real SSH, Docker container, or local shell.
            </p>
          </button>
        </div>
      </div>

      {/* Bottom 2-column summary: Active Tickets + 4 Project Environments */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div className="rounded-xl border border-[var(--border)] bg-[var(--surface)] p-5 shadow-sm">
          <div className="flex items-center justify-between mb-3">
            <h3 className="font-bold text-sm flex items-center gap-2">
              <Bot className="w-4 h-4 text-[var(--accent)]" /> Jump into a Ticket Thread
            </h3>
            <button onClick={() => onNavigate("board")} className="text-xs font-semibold text-[var(--accent)] hover:underline">
              View All ({issues.length})
            </button>
          </div>
          <div className="space-y-2">
            {issues.slice(0, 4).map((t) => (
              <button
                key={t.key}
                onClick={() => onOpenThread(t.key)}
                className="w-full text-left flex items-center justify-between p-3 rounded-lg border border-[var(--border)] hover:border-[var(--accent)] hover:bg-[var(--surface-subtle)] transition"
              >
                <div>
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-xs font-bold text-[var(--accent)]">{t.key}</span>
                    <span className="text-xs px-2 py-0.5 rounded-full bg-[var(--surface-subtle)] text-[var(--text-muted)] font-medium uppercase">
                      {t.status}
                    </span>
                  </div>
                  <div className="text-sm font-semibold mt-0.5">{t.summary}</div>
                </div>
                <Terminal className="w-4 h-4 text-[var(--text-muted)]" />
              </button>
            ))}
          </div>
        </div>

        <div className="rounded-xl border border-[var(--border)] bg-[var(--surface)] p-5 shadow-sm">
          <div className="flex items-center justify-between mb-3">
            <h3 className="font-bold text-sm flex items-center gap-2">
              <Server className="w-4 h-4 text-emerald-600" /> 4 Core Project Environments
            </h3>
            <button onClick={() => onNavigate("servers")} className="text-xs font-semibold text-[var(--accent)] hover:underline">
              Manage Servers
            </button>
          </div>
          <div className="grid grid-cols-2 gap-2.5">
            {projectEnvs.map((srv) => (
              <div key={srv.id} className="p-3 rounded-lg border border-[var(--border)] bg-[var(--surface-subtle)]/60">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-bold uppercase">{srv.env_tier}</span>
                  <span className={`text-[10px] font-bold px-2 py-0.5 rounded-full ${srv.read_only ? "bg-red-500/15 text-red-600 dark:text-red-400" : "bg-emerald-500/15 text-emerald-700 dark:text-emerald-400"}`}>
                    {srv.read_only ? "GUARDED" : srv.status.toUpperCase()}
                  </span>
                </div>
                <div className="text-xs font-semibold mt-1 truncate">{srv.name}</div>
                <div className="text-[11px] font-mono text-[var(--text-muted)] mt-0.5">
                  {srv.exec_mode} · {srv.host}
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
