"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Bot, Hourglass, Loader2, Play, Square } from "lucide-react";
import { api, type Member, type Orchestration } from "@/lib/api";

/** What a sleeping orchestrator waits for, in words. */
function waitingFor(o: Orchestration): string {
  const w = o.waiting;
  switch (w.event) {
    case "ci":
      return `CI result of MR !${w.mr_iid}`;
    case "merge":
      return `a person to merge MR !${w.mr_iid} in GitLab`;
    case "deploy":
      return `${w.environment} to run ${w.version}`;
    case "human":
      return `an answer: ${w.question ?? ""}`;
    default:
      return "something to happen";
  }
}

const DONE_STYLE: Record<string, string> = {
  done: "text-emerald-700 dark:text-emerald-300",
  blocked: "text-red-700 dark:text-red-300",
  stopped: "text-[var(--text-muted)]",
};

/**
 * The ticket's orchestrator: Run starts it, Stop ends it after the turn in progress. While it runs or sleeps the
 * bar polls, and calls onActivity when something changed so the thread shows the new messages.
 */
export function OrchestratorBar({ projectId, threadKey, member, onActivity }: {
  projectId: string;
  threadKey: string;
  member: Member;
  onActivity: () => void;
}) {
  const [orch, setOrch] = useState<Orchestration | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const seen = useRef("");
  const activity = useRef(onActivity); // the parent's callback may change every render; the polling must not
  useEffect(() => { activity.current = onActivity; }, [onActivity]);

  const load = useCallback(async () => {
    try {
      const o = await api.getOrchestrator(projectId, threadKey);
      setOrch(o);
      const mark = `${o.state}|${o.updated_at}`;
      if (seen.current && seen.current !== mark) activity.current();
      seen.current = mark;
    } catch {
      setOrch(null); // never ran on this ticket
    }
  }, [projectId, threadKey]);

  useEffect(() => {
    seen.current = "";
    setOrch(null);
    setError("");
    load();
  }, [load]);

  const active = orch?.state === "running" || orch?.state === "waiting";
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => { load(); activity.current(); }, 4000);
    return () => clearInterval(t);
  }, [active, load]);

  async function act(call: () => Promise<Orchestration>) {
    setBusy(true);
    setError("");
    try {
      const o = await call();
      setOrch(o);
      seen.current = `${o.state}|${o.updated_at}`;
      activity.current();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="px-4 py-2 border-b border-[var(--border)] bg-violet-500/5 flex flex-wrap items-center gap-2 text-[11px]">
      <Bot className="w-4 h-4 text-violet-600 dark:text-violet-300 shrink-0" />
      {orch?.state === "running" && (
        <span className="inline-flex items-center gap-1.5 font-semibold text-violet-700 dark:text-violet-300">
          <Loader2 className="w-3.5 h-3.5 animate-spin" /> Orchestrator is working
          <span className="font-normal text-[var(--text-muted)]">
            (turn {orch.turns + 1}, {orch.delegations} delegations so far)
          </span>
        </span>
      )}
      {orch?.state === "waiting" && (
        <span className="inline-flex items-center gap-1.5 font-semibold text-amber-700 dark:text-amber-300 min-w-0">
          <Hourglass className="w-3.5 h-3.5 shrink-0" />
          <span className="truncate">Orchestrator waits for {waitingFor(orch)}</span>
          {orch.waiting.event === "human" && (
            <span className="font-normal text-[var(--text-muted)]">— reply below without @tag</span>
          )}
        </span>
      )}
      {orch && !active && (
        <span className={`min-w-0 truncate ${DONE_STYLE[orch.state] ?? ""}`} title={orch.summary}>
          Orchestrator {orch.state}{orch.summary ? `: ${orch.summary}` : ""}
        </span>
      )}
      {!orch && (
        <span className="text-[var(--text-muted)]">
          The orchestrator can run this ticket for you: BA → DEV → CI → REVIEWER → (you merge) → TESTER on dev.
        </span>
      )}
      <span className="ml-auto flex items-center gap-1.5">
        {active ? (
          <button
            onClick={() => act(() => api.stopOrchestrator(projectId, threadKey, member.id))}
            disabled={busy}
            className="inline-flex items-center gap-1 rounded-md border border-[var(--border)] bg-[var(--surface)] px-2.5 py-1 font-semibold hover:border-red-400 disabled:opacity-50 cursor-pointer"
          >
            <Square className="w-3 h-3" /> Stop
          </button>
        ) : (
          <button
            onClick={() => act(() => api.startOrchestrator(projectId, threadKey, member.id))}
            disabled={busy}
            className="inline-flex items-center gap-1 rounded-md bg-violet-600 text-white px-2.5 py-1 font-semibold hover:opacity-90 disabled:opacity-50 cursor-pointer"
          >
            <Play className="w-3 h-3" /> {orch ? "Run again" : "Run orchestrator"}
          </button>
        )}
      </span>
      {error && <div className="basis-full text-red-600">{error}</div>}
    </div>
  );
}
