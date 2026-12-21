"use client";

import { useState } from "react";
import { ExternalLink, MessageSquare, Plus, RefreshCw } from "lucide-react";
import { api, type JiraIssue, type JiraMode, type ThreadInfo } from "@/lib/api";

const CATEGORY_ORDER: Record<JiraIssue["status_category"], number> = { todo: 0, in_progress: 1, done: 2 };
const CATEGORY_BADGE: Record<JiraIssue["status_category"], string> = {
  todo: "bg-slate-500/15 text-slate-700 dark:text-slate-300",
  in_progress: "bg-blue-500/15 text-blue-700 dark:text-blue-300",
  done: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
};

interface Props {
  projectId: string;
  jiraKey: string;
  mode: JiraMode;
  issues: JiraIssue[];
  statuses: string[];
  threads: ThreadInfo[];
  error: string;
  onRefresh: () => Promise<void>;
  onOpenThread: (key: string) => void;
  onOpenSettings: () => void;
}

/** Columns are the Jira statuses the issues are in: in workflow order when known, else To Do → In Progress → Done. */
function columnsOf(issues: JiraIssue[], workflow: string[]) {
  const cols: { status: string; category: JiraIssue["status_category"]; firstSeen: number }[] = [];
  issues.forEach((i, idx) => {
    if (!cols.some((c) => c.status === i.status)) cols.push({ status: i.status, category: i.status_category, firstSeen: idx });
  });
  const rank = (s: string) => (workflow.includes(s) ? workflow.indexOf(s) : workflow.length);
  return cols.sort(
    (a, b) => CATEGORY_ORDER[a.category] - CATEGORY_ORDER[b.category] || rank(a.status) - rank(b.status) || a.firstSeen - b.firstSeen,
  );
}

export function JiraBoard({ projectId, jiraKey, mode, issues, statuses, threads, error, onRefresh, onOpenThread, onOpenSettings }: Props) {
  const [showNew, setShowNew] = useState(false);
  const [summary, setSummary] = useState("");
  const [desc, setDesc] = useState("");
  const [busy, setBusy] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const roleOf = Object.fromEntries(threads.map((t) => [t.thread_key, t.active_role]));
  const columns = columnsOf(issues, statuses);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    if (!summary.trim()) return;
    setBusy(true);
    try {
      const created = await api.createIssue(projectId, { summary: summary.trim(), description: desc.trim() });
      setSummary("");
      setDesc("");
      setShowNew(false);
      await onRefresh();
      onOpenThread(created.key);
    } catch (err) {
      alert(`Could not create the issue in Jira: ${String(err)}`);
    } finally {
      setBusy(false);
    }
  }

  async function refresh() {
    setRefreshing(true);
    try {
      await onRefresh();
    } finally {
      setRefreshing(false);
    }
  }

  return (
    <div className="p-5 flex flex-col h-full gap-4 overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-bold flex items-center gap-2">
            Jira Board — <span className="font-mono">{jiraKey}</span>
            <span
              className={`text-[11px] font-bold px-2 py-0.5 rounded-full ${
                mode === "mock" ? "bg-amber-500/15 text-amber-700 dark:text-amber-300" : "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
              }`}
            >
              {mode === "mock" ? "Mock Jira" : mode === "cloud" ? "Jira Cloud" : "Jira Server/DC"}
            </span>
          </h2>
          <p className="text-xs text-[var(--text-muted)]">
            Issues read live from the linked Jira project. Open one to work on it in the project workspace.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={refresh}
            className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--surface)] px-3 py-2 text-xs font-semibold hover:border-[var(--accent)] cursor-pointer"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${refreshing ? "animate-spin" : ""}`} /> Refresh
          </button>
          <button
            onClick={() => setShowNew((v) => !v)}
            disabled={!!error}
            className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--accent)] px-3.5 py-2 text-xs font-semibold text-white hover:opacity-90 disabled:opacity-40 cursor-pointer"
          >
            <Plus className="w-4 h-4" /> New Issue
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-xl border border-red-500/30 bg-red-500/10 p-4 text-xs text-red-700 dark:text-red-300 flex items-center justify-between gap-3">
          <span>Cannot read Jira: {error}</span>
          <button onClick={onOpenSettings} className="font-semibold underline cursor-pointer shrink-0">
            Check Jira Connection
          </button>
        </div>
      )}

      {showNew && (
        <form
          onSubmit={handleCreate}
          className="rounded-xl border border-[var(--border)] bg-[var(--surface)] p-4 grid grid-cols-1 md:grid-cols-4 gap-3 shadow-sm"
        >
          <input
            value={summary}
            onChange={(e) => setSummary(e.target.value)}
            placeholder="Summary (e.g. Add webhook signature check)"
            required
            className="md:col-span-4 rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs"
          />
          <input
            value={desc}
            onChange={(e) => setDesc(e.target.value)}
            placeholder="Description / acceptance criteria..."
            className="md:col-span-3 rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs"
          />
          <button
            disabled={busy}
            type="submit"
            className="rounded-lg bg-[var(--accent)] text-white text-xs font-semibold px-4 py-2 hover:opacity-90 cursor-pointer"
          >
            {busy ? "Creating..." : `Create in ${jiraKey} & Open`}
          </button>
        </form>
      )}

      <div className="flex gap-3.5 flex-1 overflow-x-auto pb-2">
        {columns.map((col) => {
          const items = issues.filter((i) => i.status === col.status);
          return (
            <div
              key={col.status}
              className="w-72 shrink-0 rounded-xl border border-[var(--border)] bg-[var(--surface-subtle)]/70 flex flex-col overflow-hidden min-h-[340px]"
            >
              <div className="px-3.5 py-2.5 border-b border-[var(--border)] bg-[var(--surface)] flex items-center justify-between">
                <span className="text-xs font-bold uppercase tracking-wide">{col.status}</span>
                <span className={`text-[11px] font-bold px-2 py-0.5 rounded-full ${CATEGORY_BADGE[col.category]}`}>
                  {items.length}
                </span>
              </div>
              <div className="p-2.5 space-y-2.5 overflow-y-auto flex-1">
                {items.map((i) => (
                  <div
                    key={i.key}
                    className="rounded-lg border border-[var(--border)] bg-[var(--surface)] p-3 shadow-xs hover:border-[var(--accent)] transition"
                  >
                    <div className="flex items-center justify-between mb-1">
                      <span className="font-mono text-[11px] font-bold text-[var(--accent)]">{i.key}</span>
                      {roleOf[i.key] && (
                        <span className="text-[10px] font-semibold px-1.5 py-0.5 rounded bg-[var(--surface-subtle)] text-[var(--text-muted)]">
                          {roleOf[i.key]} Agent
                        </span>
                      )}
                    </div>
                    <button
                      onClick={() => onOpenThread(i.key)}
                      className="text-left font-semibold text-xs leading-snug hover:text-[var(--accent)] block w-full cursor-pointer"
                    >
                      {i.summary}
                    </button>
                    {i.description && (
                      <p className="text-[11px] text-[var(--text-muted)] mt-1 line-clamp-2">{i.description}</p>
                    )}
                    <div className="mt-2.5 pt-2 border-t border-[var(--border)] flex items-center justify-between">
                      <button
                        onClick={() => onOpenThread(i.key)}
                        className="inline-flex items-center gap-1 text-[11px] font-semibold text-[var(--accent)] hover:underline cursor-pointer"
                      >
                        <MessageSquare className="w-3 h-3" /> Open thread
                      </button>
                      <span className="text-[10px] text-[var(--text-muted)] truncate max-w-[110px]">{i.assignee}</span>
                      {i.url && (
                        <a
                          href={i.url}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-0.5 text-[10px] font-semibold text-[var(--text-muted)] hover:text-[var(--text)]"
                        >
                          Jira <ExternalLink className="w-3 h-3" />
                        </a>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          );
        })}
        {!error && issues.length === 0 && (
          <div className="text-xs text-[var(--text-muted)] p-6">No issues in {jiraKey} yet.</div>
        )}
      </div>
    </div>
  );
}
