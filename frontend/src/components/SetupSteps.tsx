"use client";

import { useEffect, useState } from "react";
import { CheckCircle2, Circle, ExternalLink, Loader2, MinusCircle, RotateCw, XCircle } from "lucide-react";
import { api, type SetupStatus } from "@/lib/api";

const RETRYABLE = new Set(["tools", "jenkins", "pipeline_mr", "sandboxes"]);

/** Polls a new project's setup while it runs. */
export function useSetupStatus(projectId: string | null) {
  const [status, setStatus] = useState<SetupStatus | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!projectId) return;
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const s = await api.setupStatus(projectId);
        if (stop) return;
        setStatus(s);
        if (s.state === "running") timer = setTimeout(poll, 1000);
      } catch {
        if (!stop) timer = setTimeout(poll, 3000);
      }
    };
    poll();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [projectId, tick]);
  const retry = async (step: string) => {
    if (!projectId) return;
    setStatus(await api.retrySetupStep(projectId, step));
    setTick((t) => t + 1);
  };
  return { status, retry };
}

/** Each step of a new project's setup: what it does, how it went, a link, and Retry when it failed. */
export function SetupSteps({ status, onRetry, compact = false }: {
  status: SetupStatus;
  onRetry: (step: string) => void;
  compact?: boolean;
}) {
  return (
    <div className="space-y-2">
      <ul className={compact ? "space-y-1" : "space-y-2"}>
        {status.steps.map((s) => (
          <li
            key={s.id}
            className={`flex items-start gap-2.5 ${compact ? "" : "rounded-lg border border-[var(--border)] px-3 py-2"} ${
              s.state === "skipped" ? "opacity-50" : ""
            }`}
          >
            <span className="mt-0.5 shrink-0">
              {s.state === "done" && <CheckCircle2 className="w-4 h-4 text-emerald-600" />}
              {s.state === "running" && <Loader2 className="w-4 h-4 animate-spin text-[var(--accent)]" />}
              {s.state === "failed" && <XCircle className="w-4 h-4 text-red-600" />}
              {s.state === "pending" && <Circle className="w-4 h-4 text-[var(--text-muted)]" />}
              {s.state === "skipped" && <MinusCircle className="w-4 h-4 text-[var(--text-muted)]" />}
            </span>
            <div className="min-w-0 flex-1">
              <div className="text-xs font-semibold flex items-center gap-2">
                {s.label}
                {s.link && (
                  <a href={s.link} target="_blank" rel="noreferrer" className="text-[var(--accent)] inline-flex items-center gap-0.5 font-normal">
                    open <ExternalLink className="w-3 h-3" />
                  </a>
                )}
              </div>
              {s.detail && (
                <div className={`text-[11px] break-words ${s.state === "failed" ? "text-red-600 dark:text-red-400" : "text-[var(--text-muted)]"}`}>
                  {s.detail}
                </div>
              )}
            </div>
            {s.state === "failed" && RETRYABLE.has(s.id) && (
              <button
                onClick={() => onRetry(s.id)}
                className="shrink-0 inline-flex items-center gap-1 rounded-md border border-[var(--border)] px-2 py-0.5 text-[11px] font-semibold cursor-pointer hover:border-[var(--accent)]"
              >
                <RotateCw className="w-3 h-3" /> Retry
              </button>
            )}
          </li>
        ))}
      </ul>
      {status.todo.length > 0 && (
        <div className="rounded-lg border border-amber-400/60 bg-amber-500/10 px-3 py-2 text-xs space-y-1">
          <div className="font-semibold">Left for a person</div>
          {status.todo.map((t) => (
            <div key={t.key} className="flex items-center gap-2">
              {t.text}
              {t.link && (
                <a href={t.link} target="_blank" rel="noreferrer" className="text-[var(--accent)] inline-flex items-center gap-0.5">
                  open <ExternalLink className="w-3 h-3" />
                </a>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
