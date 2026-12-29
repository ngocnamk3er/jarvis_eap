"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  ExternalLink,
  FileCode2,
  Hash,
  Hourglass,
  XCircle,
  Play,
  RefreshCw,
  Save,
  Send,
  ShieldAlert,
  Terminal as TerminalIcon,
  Wrench,
} from "lucide-react";
import { LiveRunCard, Thinking } from "@/components/LiveRunCard";
import { MentionInput } from "@/components/MentionInput";
import { OrchestratorBar } from "@/components/OrchestratorBar";
import {
  api,
  PROJECT_THREAD,
  type AgentConfig,
  type ExecResult,
  type JiraIssue,
  type Member,
  type Project,
  type ServerItem,
  type ThreadInfo,
  type ThreadMessage,
  type ThreadTurnResult,
} from "@/lib/api";
import { mergeMessages, useThreadLive } from "@/lib/useThreadLive";

interface Props {
  project: Project;
  jiraKey: string;
  issues: JiraIssue[];
  threads: ThreadInfo[];
  threadKey: string;
  onSelectThread: (key: string) => void;
  activeMember: Member;
  agents: AgentConfig[]; // the project's agents: what "@" offers in the chat box
  servers: ServerItem[];
  selectedServerId: string;
  onSelectServer: (id: string) => void;
  onIssueUpdated: (issue: JiraIssue) => void;
  onThreadsChanged: () => void;
  onIssuesChanged: () => void;
}

const ROLE_BADGE: Record<string, string> = {
  PO: "bg-purple-500/15 text-purple-700 dark:text-purple-300",
  PM: "bg-indigo-500/15 text-indigo-700 dark:text-indigo-300",
  BA: "bg-pink-500/15 text-pink-700 dark:text-pink-300",
  DEV: "bg-blue-500/15 text-blue-700 dark:text-blue-300",
  REVIEWER: "bg-cyan-500/15 text-cyan-700 dark:text-cyan-300",
  TESTER: "bg-amber-500/15 text-amber-700 dark:text-amber-300",
  DEVOPS: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
  TECH_LEAD: "bg-rose-500/15 text-rose-700 dark:text-rose-300",
  ORCHESTRATOR: "bg-violet-500/15 text-violet-700 dark:text-violet-300",
};

const STATUS_DOT: Record<JiraIssue["status_category"], string> = {
  todo: "bg-slate-400",
  in_progress: "bg-blue-500",
  done: "bg-emerald-500",
};

export function WorkspaceView({
  project,
  jiraKey,
  issues,
  threads,
  threadKey,
  onSelectThread,
  activeMember,
  agents,
  servers,
  selectedServerId,
  onSelectServer,
  onIssueUpdated,
  onThreadsChanged,
  onIssuesChanged,
}: Props) {
  const [messages, setMessages] = useState<ThreadMessage[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [busyLabel, setBusyLabel] = useState("");
  const [statusOptions, setStatusOptions] = useState<string[]>([]);
  const [threadFilter, setThreadFilter] = useState("");

  // Right pane: Terminal or Files
  const [rightTab, setRightTab] = useState<"terminal" | "files">("terminal");
  const [cmdInput, setCmdInput] = useState("");
  const [execHistory, setExecHistory] = useState<ExecResult[]>([]);
  const [runningCmd, setRunningCmd] = useState(false);

  const [files, setFiles] = useState<{ path: string; is_dir: boolean; size: number }[]>([]);
  const [openFilePath, setOpenFilePath] = useState<string>("");
  const [fileContent, setFileContent] = useState<string>("");
  const [saveNotice, setSaveNotice] = useState<string>("");

  const chatEndRef = useRef<HTMLDivElement>(null);
  const stickToBottom = useRef(true); // follow new output unless the reader scrolled up
  const selectedServer = servers.find((s) => s.id === selectedServerId) || servers[0];
  const isProjectThread = threadKey === PROJECT_THREAD;
  const issue = isProjectThread ? undefined : issues.find((i) => i.key === threadKey);
  const thread = threads.find((t) => t.thread_key === threadKey);
  const roleOf = Object.fromEntries(threads.map((t) => [t.thread_key, t.active_role]));

  useEffect(() => {
    setMessages([]);
    stickToBottom.current = true;
    api.listThreadMessages(project.id, threadKey)
      .then((loaded) => setMessages((live) => mergeMessages(loaded, live))) // keep what streamed in meanwhile
      .catch(console.error);
  }, [project.id, threadKey]);

  // What the agents are doing right now, and the messages saved meanwhile (no reload needed).
  const liveRuns = useThreadLive(project.id, threadKey, (m) => setMessages((prev) => mergeMessages(prev, [m])));

  // The orchestrator works in the background: pull in what it (and the agents it delegates to) added.
  const onOrchestratorActivity = useCallback(() => {
    api.listThreadMessages(project.id, threadKey)
      .then((m) => setMessages((prev) => (m.length === prev.length ? prev : m)))
      .catch(() => undefined);
    onThreadsChanged();
    onIssuesChanged();
  }, [project.id, threadKey, onThreadsChanged, onIssuesChanged]);

  useEffect(() => {
    setStatusOptions([]);
    if (!isProjectThread) {
      api.listTransitions(project.id, threadKey).then((r) => setStatusOptions(r.statuses)).catch(() => setStatusOptions([]));
    }
  }, [project.id, threadKey, isProjectThread, issue?.status]);

  useEffect(() => {
    if (stickToBottom.current) chatEndRef.current?.scrollIntoView({ behavior: "auto", block: "end" });
  }, [messages, liveRuns]);

  useEffect(() => {
    if (rightTab === "files" && selectedServer) {
      refreshFiles();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rightTab, selectedServer?.id]);

  async function refreshFiles() {
    if (!selectedServer) return;
    try {
      const res = await api.listFiles(selectedServer.id);
      setFiles(res.files);
    } catch {
      setFiles([]);
    }
  }

  async function handleOpenFile(path: string) {
    if (!selectedServer) return;
    setOpenFilePath(path);
    setSaveNotice("");
    try {
      const res = await api.readFile(selectedServer.id, path);
      setFileContent(res.content);
    } catch (err) {
      setFileContent(String(err));
    }
  }

  async function handleSaveFile() {
    if (!selectedServer || !openFilePath) return;
    try {
      const res = await api.writeFile(selectedServer.id, openFilePath, fileContent);
      setSaveNotice(res.message);
    } catch (err) {
      setSaveNotice(`Error: ${String(err)}`);
    }
  }

  async function changeStatus(status: string) {
    if (!issue || !status) return;
    try {
      onIssueUpdated(await api.transitionIssue(project.id, issue.key, status));
    } catch (err) {
      alert(`Jira refused the move: ${String(err)}`);
    }
  }

  /** Run one request that may go through several agents, then pull in what it changed. */
  async function runTurn(label: string, call: () => Promise<ThreadTurnResult>) {
    setSending(true);
    setBusyLabel(label);
    try {
      const res = await call();
      setMessages((prev) => mergeMessages(prev, res.messages)); // some may have streamed in already
      if (res.issue) onIssueUpdated(res.issue);
      if (res.switched_server_id) onSelectServer(res.switched_server_id);
    } catch (err) {
      alert(`Agent call failed: ${String(err)}`);
    } finally {
      setSending(false);
      setBusyLabel("");
      onThreadsChanged();
      onIssuesChanged(); // a coordinator turn can move other tickets too
    }
  }

  async function sendChat(overrideText?: string) {
    const text = (overrideText ?? input).trim();
    if (!text || sending) return;
    setInput("");
    // Show the human message at once; the server echoes it back with the agents' replies.
    const optimistic: ThreadMessage = {
      id: `local-${Date.now()}`,
      thread_key: threadKey,
      sender_type: "human",
      sender_name: activeMember.name,
      role: activeMember.role,
      content: text,
      tool_calls: [],
      target_server_id: null,
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, optimistic]);
    stickToBottom.current = true;
    await runTurn(isProjectThread && !/@\w+/.test(text) ? "PM is coordinating the agents..." : "Agent working...", async () => {
      const res = await api.chatThread(project.id, threadKey, {
        sender_member_id: activeMember.id,
        message: text,
        target_server_id: selectedServer?.id ?? null,
      });
      setMessages((prev) => prev.filter((m) => m.id !== optimistic.id));
      return res;
    });
  }

  const pending = thread?.pending_handoff ?? null;

  async function runTerminalCommand(overrideCmd?: string) {
    if (!selectedServer) return;
    const cmd = (overrideCmd ?? cmdInput).trim();
    if (!cmd || runningCmd) return;
    setCmdInput("");
    setRunningCmd(true);
    try {
      const res = await api.execServer(selectedServer.id, cmd);
      setExecHistory((prev) => [...prev, res]);
    } catch (err) {
      setExecHistory((prev) => [
        ...prev,
        {
          server_id: selectedServer.id,
          server_name: selectedServer.name,
          exec_mode: selectedServer.exec_mode,
          command: cmd,
          exit_code: 1,
          stdout: "",
          stderr: String(err),
          duration_ms: 0,
          blocked: false,
        },
      ]);
    } finally {
      setRunningCmd(false);
    }
  }

  const filtered = issues.filter((i) =>
    `${i.key} ${i.summary}`.toLowerCase().includes(threadFilter.trim().toLowerCase()),
  );
  const quickActions = isProjectThread
    ? [
        ["📋 What is open in Jira?", "What is open in Jira right now? Do not delegate anything."],
        ["🧭 Plan the next steps", "Look at the open tickets and propose who should do what next. Do not delegate yet."],
      ]
    : [
        ["⚡ Run my role agent", "Read the ticket and work on it"],
        ["🖥️ run: ls -la & read code", "run: ls -la && cat src/refund_service.py"],
        ["→ Hand off to @tester", "@tester run QA verification on TEST server for this ticket"],
        ["→ Hand off to @devops", "@devops inspect STAGING cluster and prepare rollout"],
      ];

  return (
    <div className="flex h-full overflow-hidden">
      {/* LEFT: threads of this project — the project thread, then one per Jira issue */}
      <div className="w-60 shrink-0 border-r border-[var(--border)] bg-[var(--surface)] flex flex-col overflow-hidden">
        <div className="px-3 py-2.5 border-b border-[var(--border)]">
          <div className="text-[10px] font-bold uppercase tracking-wider text-[var(--text-muted)]">Workspace</div>
          <div className="text-sm font-bold truncate">{project.name}</div>
          <div className="text-[11px] text-[var(--text-muted)]">
            Jira <span className="font-mono font-semibold">{jiraKey}</span> · {issues.length} issues
          </div>
        </div>
        <button
          onClick={() => onSelectThread(PROJECT_THREAD)}
          className={`mx-2 mt-2 px-2.5 py-2 rounded-lg text-left text-xs font-semibold flex items-center gap-2 cursor-pointer ${
            isProjectThread ? "bg-[var(--accent-soft)] text-[var(--accent)]" : "hover:bg-[var(--surface-subtle)]"
          }`}
        >
          <Hash className="w-3.5 h-3.5" /> Project thread
        </button>
        <input
          value={threadFilter}
          onChange={(e) => setThreadFilter(e.target.value)}
          placeholder="Filter tickets..."
          className="mx-2 mt-2 rounded-lg border border-[var(--border)] bg-[var(--bg)] px-2.5 py-1.5 text-xs"
        />
        <div className="flex-1 overflow-y-auto p-2 space-y-0.5">
          {filtered.map((i) => (
            <button
              key={i.key}
              onClick={() => onSelectThread(i.key)}
              className={`w-full text-left px-2.5 py-2 rounded-lg cursor-pointer ${
                threadKey === i.key ? "bg-[var(--accent-soft)]" : "hover:bg-[var(--surface-subtle)]"
              }`}
            >
              <div className="flex items-center justify-between gap-1">
                <span className="flex items-center gap-1.5">
                  <span className={`w-1.5 h-1.5 rounded-full ${STATUS_DOT[i.status_category]}`} title={i.status} />
                  <span className={`font-mono text-[11px] font-bold ${threadKey === i.key ? "text-[var(--accent)]" : ""}`}>{i.key}</span>
                </span>
                <span className="flex items-center gap-1">
                  {threads.find((t) => t.thread_key === i.key)?.pending_handoff && (
                    <Hourglass className="w-3 h-3 text-amber-600" aria-label="waiting for approval" />
                  )}
                  {roleOf[i.key] && (
                    <span className={`text-[9px] font-bold px-1.5 py-0.5 rounded-full ${ROLE_BADGE[roleOf[i.key]]}`}>
                      {roleOf[i.key]}
                    </span>
                  )}
                </span>
              </div>
              <div className="text-[11px] leading-snug mt-0.5 line-clamp-2 text-[var(--text-muted)]">{i.summary}</div>
            </button>
          ))}
        </div>
      </div>

      {/* MIDDLE: the selected thread */}
      <div className="flex-1 min-w-0 flex flex-col border-r border-[var(--border)] overflow-hidden bg-[var(--bg)]">
        <div className="px-4 py-3 border-b border-[var(--border)] bg-[var(--surface)] flex flex-wrap items-center justify-between gap-2">
          {issue ? (
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-xs font-bold text-[var(--accent)]">{issue.key}</span>
                <select
                  value=""
                  onChange={(e) => changeStatus(e.target.value)}
                  title="Move this issue in Jira"
                  className="rounded-md border border-[var(--border)] bg-[var(--bg)] px-1.5 py-0.5 text-[11px] font-semibold"
                >
                  <option value="">{issue.status} ▾</option>
                  {statusOptions.map((s) => (
                    <option key={s} value={s}>
                      → {s}
                    </option>
                  ))}
                </select>
                {thread && (
                  <span className={`text-[11px] font-bold px-2 py-0.5 rounded-full ${ROLE_BADGE[thread.active_role] || ""}`}>
                    Active: {thread.active_role} Agent
                  </span>
                )}
                {issue.url && (
                  <a
                    href={issue.url}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-0.5 text-[11px] font-semibold text-[var(--text-muted)] hover:text-[var(--text)]"
                  >
                    Open in Jira <ExternalLink className="w-3 h-3" />
                  </a>
                )}
              </div>
              <h2 className="text-sm font-bold mt-0.5 truncate">{issue.summary}</h2>
            </div>
          ) : isProjectThread ? (
            <div>
              <div className="font-mono text-xs font-bold text-[var(--accent)] flex items-center gap-1">
                <Hash className="w-3.5 h-3.5" /> project
              </div>
              <h2 className="text-sm font-bold mt-0.5">Project thread — the PM agent coordinates; tag @role to talk to one directly</h2>
            </div>
          ) : (
            <div className="text-xs text-[var(--text-muted)]">
              {threadKey} is not in the current Jira results. It may have moved out of {jiraKey}.
            </div>
          )}
          <span className="text-[11px] text-[var(--text-muted)]">
            Speaking as <strong>{activeMember.name}</strong> ({activeMember.role})
          </span>
        </div>
        {issue && (
          <OrchestratorBar projectId={project.id} threadKey={threadKey} member={activeMember}
                           onActivity={onOrchestratorActivity} />
        )}

        <div
          className="flex-1 overflow-y-auto p-4 space-y-3.5"
          onScroll={(e) => {
            const el = e.currentTarget;
            stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
          }}
        >
          {messages.length === 0 && liveRuns.length === 0 && (
            <div className="text-xs text-[var(--text-muted)] text-center py-10">
              No messages yet. Ask your agent, or type <code>@</code> to pick an agent to talk to.
            </div>
          )}
          {messages.map((m) =>
            m.sender_type === "system" ? (
              <div key={m.id} className="flex justify-center">
                <div className="max-w-[85%] rounded-lg border border-dashed border-[var(--border)] bg-[var(--surface-subtle)] px-3 py-1.5 text-[11px] text-[var(--text-muted)] whitespace-pre-wrap">
                  {m.content}
                </div>
              </div>
            ) : (
            <div
              key={m.id}
              className={`rounded-xl border p-3.5 shadow-xs ${
                m.sender_type === "human"
                  ? "bg-[var(--accent-soft)] border-blue-300/60 dark:border-blue-500/30 ml-8"
                  : "bg-[var(--surface)] border-[var(--border)] mr-4"
              }`}
            >
              <div className="flex items-center justify-between mb-1.5">
                <div className="flex items-center gap-2">
                  <span className={`text-[10px] font-bold px-2 py-0.5 rounded-full ${ROLE_BADGE[m.role] || ""}`}>
                    {m.role}
                  </span>
                  <span className="text-xs font-bold">{m.sender_name}</span>
                </div>
                <span className="text-[10px] text-[var(--text-muted)]">
                  {new Date(m.created_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
                </span>
              </div>
              {m.thinking && (
                <div className="mb-1.5">
                  <Thinking text={m.thinking} live={false} />
                </div>
              )}
              <div className="text-xs leading-relaxed whitespace-pre-wrap">{m.content}</div>

              {m.tool_calls && m.tool_calls.length > 0 && (
                <div className="mt-2.5 space-y-2">
                  {m.tool_calls.map((tc, i) => (
                    <div
                      key={i}
                      className="rounded-lg border border-[var(--border)] bg-[var(--surface-subtle)] p-2.5 font-mono text-[11px]"
                    >
                      <div className="flex items-center justify-between mb-1 font-sans">
                        <span className="font-semibold text-[var(--accent)] flex items-center gap-1.5">
                          <Wrench className="w-3 h-3" /> {tc.summary}
                        </span>
                        <span className={tc.ok ? "text-emerald-600 dark:text-emerald-400 font-bold" : "text-red-500 font-bold"}>
                          {tc.ok ? "OK" : "ERR"}
                        </span>
                      </div>
                      <pre className="whitespace-pre-wrap text-[var(--text-muted)] overflow-x-auto max-h-40">
                        {tc.output}
                      </pre>
                      {tc.images && tc.images.length > 0 && (
                        <div className="mt-2 flex flex-wrap gap-2">
                          {tc.images.map((src) => (
                            <a key={src} href={src} target="_blank" rel="noreferrer" title="Open the screenshot">
                              {/* eslint-disable-next-line @next/next/no-img-element */}
                              <img src={src} alt="Screenshot taken by the agent"
                                className="max-h-56 rounded-md border border-[var(--border)] bg-white" />
                            </a>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
            ),
          )}
          {liveRuns.map((run) => (
            <LiveRunCard key={run.run} run={run} badge={ROLE_BADGE} />
          ))}
          {sending && liveRuns.length === 0 && (
            <div className="text-[11px] text-[var(--text-muted)] flex items-center gap-1.5 animate-pulse">
              <Hourglass className="w-3.5 h-3.5" /> {busyLabel}
            </div>
          )}
          <div ref={chatEndRef} />
        </div>

        <div className="p-3.5 border-t border-[var(--border)] bg-[var(--surface)] space-y-2">
          {pending && (
            <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-2.5 text-xs space-y-1.5">
              <div className="font-semibold text-amber-800 dark:text-amber-200 flex items-center gap-1.5">
                <Hourglass className="w-3.5 h-3.5" /> {pending.from_name} wants to hand this to {pending.role}
              </div>
              <div className="text-[11px] text-[var(--text-muted)] whitespace-pre-wrap line-clamp-4">{pending.summary}</div>
              <div className="text-[10px] text-[var(--text-muted)]">Why it waits: {pending.reason}</div>
              <div className="flex gap-2 pt-0.5">
                <button
                  disabled={sending}
                  onClick={() =>
                    runTurn(`${pending.role} agent working...`, () =>
                      api.approveHandoff(project.id, threadKey, activeMember.id),
                    )
                  }
                  className="inline-flex items-center gap-1 rounded-md bg-emerald-600 text-white px-2.5 py-1 text-[11px] font-semibold disabled:opacity-50 cursor-pointer"
                >
                  <CheckCircle2 className="w-3.5 h-3.5" /> Approve as {activeMember.name}
                </button>
                <button
                  disabled={sending}
                  onClick={() => runTurn("", () => api.dismissHandoff(project.id, threadKey, activeMember.id))}
                  className="inline-flex items-center gap-1 rounded-md border border-[var(--border)] bg-[var(--surface)] px-2.5 py-1 text-[11px] font-semibold disabled:opacity-50 cursor-pointer"
                >
                  <XCircle className="w-3.5 h-3.5" /> Dismiss
                </button>
              </div>
            </div>
          )}
          <div className="flex flex-wrap gap-1.5">
            {quickActions.map(([label, text]) => (
              <button
                key={label}
                onClick={() => sendChat(text)}
                className="text-[11px] px-2.5 py-1 rounded-full border border-[var(--border)] bg-[var(--surface-subtle)] hover:border-[var(--accent)] cursor-pointer"
              >
                {label}
              </button>
            ))}
          </div>
          <div className="flex gap-2">
            <MentionInput
              value={input}
              onChange={setInput}
              onSubmit={() => sendChat()}
              agents={agents}
              badge={ROLE_BADGE}
              placeholder={
                isProjectThread
                  ? "Ask about the project, or type @ to talk to one agent (e.g. @po)"
                  : `Work on ${threadKey}, type @ to pick an agent, or 'run: docker ps'...`
              }
            />
            <button
              disabled={sending}
              onClick={() => sendChat()}
              className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--accent)] px-4 py-2 text-xs font-semibold text-white hover:opacity-90 disabled:opacity-50 cursor-pointer"
            >
              <Send className="w-3.5 h-3.5" /> {sending ? "Running..." : "Send"}
            </button>
          </div>
        </div>
      </div>

      {/* RIGHT: the project's servers — terminal & files */}
      <div className="w-[38%] min-w-[340px] flex flex-col overflow-hidden bg-[var(--surface)]">
        <div className="px-3.5 py-2.5 border-b border-[var(--border)] flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="text-[11px] font-bold text-[var(--text-muted)]">Sandbox:</span>
            <select
              value={selectedServer?.id || ""}
              onChange={(e) => onSelectServer(e.target.value)}
              className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-2.5 py-1.5 text-xs font-semibold max-w-[230px]"
            >
              {servers
                .filter((s) => s.exec_mode === "sandbox")
                .map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
            </select>
          </div>

          <div className="flex items-center gap-1 bg-[var(--surface-subtle)] p-0.5 rounded-lg border border-[var(--border)]">
            <button
              onClick={() => setRightTab("terminal")}
              className={`px-2.5 py-1 rounded-md text-xs font-semibold flex items-center gap-1 cursor-pointer ${
                rightTab === "terminal" ? "bg-[var(--surface)] shadow-xs text-[var(--accent)]" : "text-[var(--text-muted)]"
              }`}
            >
              <TerminalIcon className="w-3.5 h-3.5" /> Terminal
            </button>
            <button
              onClick={() => setRightTab("files")}
              className={`px-2.5 py-1 rounded-md text-xs font-semibold flex items-center gap-1 cursor-pointer ${
                rightTab === "files" ? "bg-[var(--surface)] shadow-xs text-[var(--accent)]" : "text-[var(--text-muted)]"
              }`}
            >
              <FileCode2 className="w-3.5 h-3.5" /> Files
            </button>
          </div>
        </div>

        {selectedServer?.read_only && (
          <div className="px-3.5 py-2 bg-red-500/10 border-b border-red-500/25 text-red-700 dark:text-red-300 text-[11px] flex items-center gap-2 font-medium">
            <ShieldAlert className="w-4 h-4 shrink-0" />
            PRODUCTION Read-Only Guard Active — mutating commands (rm, kubectl apply, etc.) are blocked.
          </div>
        )}

        {rightTab === "terminal" ? (
          <div className="flex-1 flex flex-col overflow-hidden">
            {/* Quick real commands */}
            <div className="px-3 py-2 border-b border-[var(--border)] bg-[var(--surface-subtle)]/60 flex flex-wrap gap-1.5">
              {["ls -la", "pwd && hostname", "cat docker-compose.yml", "docker ps", "kubectl version --client"].map((c) => (
                <button
                  key={c}
                  onClick={() => runTerminalCommand(c)}
                  className="text-[11px] font-mono px-2 py-0.5 rounded border border-[var(--border)] bg-[var(--surface)] hover:border-[var(--accent)] cursor-pointer"
                >
                  $ {c}
                </button>
              ))}
            </div>

            {/* Dark terminal output */}
            <div className="flex-1 bg-slate-950 text-slate-200 font-mono text-xs p-3.5 overflow-y-auto space-y-3">
              <div className="text-slate-400">
                # Sandbox shell — {selectedServer?.name} ({selectedServer?.host})
                <br /># Type any command below or click a quick button above to run it live.
              </div>
              {execHistory.map((item, idx) => (
                <div key={idx} className="space-y-1">
                  <div>
                    <span className="text-emerald-400">{selectedServer?.username || "user"}@{item.server_name}</span>
                    <span className="text-slate-500">$ </span>
                    <span className="text-white font-semibold">{item.command}</span>
                    <span className="text-slate-500 ml-2">({item.duration_ms}ms · exit {item.exit_code})</span>
                  </div>
                  {item.stdout && <pre className="whitespace-pre-wrap text-slate-200">{item.stdout}</pre>}
                  {item.stderr && <pre className="whitespace-pre-wrap text-rose-400">{item.stderr}</pre>}
                </div>
              ))}
            </div>

            {/* Command input */}
            <div className="p-2.5 border-t border-[var(--border)] bg-[var(--surface)] flex gap-2">
              <input
                value={cmdInput}
                onChange={(e) => setCmdInput(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && runTerminalCommand()}
                placeholder="Type real shell command (e.g. ls -la, git status, docker ps)..."
                className="flex-1 rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-1.5 text-xs font-mono"
              />
              <button
                disabled={runningCmd}
                onClick={() => runTerminalCommand()}
                className="inline-flex items-center gap-1 rounded-lg bg-slate-900 dark:bg-[var(--accent)] text-white px-3.5 py-1.5 text-xs font-semibold cursor-pointer"
              >
                <Play className="w-3.5 h-3.5" /> Run
              </button>
            </div>
          </div>
        ) : (
          <div className="flex-1 flex flex-col overflow-hidden p-3 gap-2.5">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-[var(--text-muted)]">
                Workspace: <code className="font-mono">{selectedServer?.work_dir}</code>
              </span>
              <button
                onClick={refreshFiles}
                className="inline-flex items-center gap-1 text-xs font-semibold text-[var(--accent)] hover:underline cursor-pointer"
              >
                <RefreshCw className="w-3.5 h-3.5" /> Refresh
              </button>
            </div>
            <div className="max-h-36 overflow-y-auto border border-[var(--border)] rounded-lg divide-y divide-[var(--border)]">
              {files.filter((f) => !f.is_dir).map((f) => (
                <button
                  key={f.path}
                  onClick={() => handleOpenFile(f.path)}
                  className={`w-full text-left px-3 py-1.5 text-xs font-mono flex justify-between hover:bg-[var(--surface-subtle)] cursor-pointer ${
                    openFilePath === f.path ? "bg-[var(--accent-soft)] text-[var(--accent)] font-bold" : ""
                  }`}
                >
                  <span>{f.path}</span>
                  <span className="text-[var(--text-muted)]">{f.size} B</span>
                </button>
              ))}
              {files.length === 0 && (
                <div className="p-3 text-xs text-[var(--text-muted)]">No files listed (ensure server is reachable).</div>
              )}
            </div>

            {openFilePath && (
              <div className="flex-1 flex flex-col gap-2 overflow-hidden">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-mono font-bold">{openFilePath}</span>
                  <button
                    disabled={selectedServer?.read_only}
                    onClick={handleSaveFile}
                    className="inline-flex items-center gap-1 rounded-md bg-[var(--accent)] text-white px-2.5 py-1 text-xs font-semibold disabled:opacity-40 cursor-pointer"
                  >
                    <Save className="w-3.5 h-3.5" /> Save to Server
                  </button>
                </div>
                <textarea
                  value={fileContent}
                  onChange={(e) => setFileContent(e.target.value)}
                  className="flex-1 w-full rounded-lg border border-[var(--border)] bg-slate-950 text-slate-100 font-mono text-xs p-3 resize-none"
                />
                {saveNotice && <div className="text-xs text-emerald-600 dark:text-emerald-400 font-medium">{saveNotice}</div>}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
