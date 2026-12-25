"use client";

import { useEffect, useState } from "react";
import { Loader2, X } from "lucide-react";
import { api, type WorkspaceSetupStatus } from "@/lib/api";

/** A new project's workspaces (local clones, Kata sandboxes) are set up in the background: this shows how it goes. */
export function WorkspaceSetupBanner({ projectId }: { projectId: string }) {
  const [status, setStatus] = useState<WorkspaceSetupStatus | null>(null);
  const [hidden, setHidden] = useState(false);

  useEffect(() => {
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    setHidden(false);
    setStatus(null);
    const poll = async () => {
      try {
        const s = await api.workspaceSetupStatus(projectId);
        if (stop) return;
        setStatus(s);
        if (s.state === "running") timer = setTimeout(poll, 3000);
      } catch {
        if (!stop) timer = setTimeout(poll, 5000);
      }
    };
    poll();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [projectId]);

  if (hidden || !status || status.state === "none") return null;
  const failed = status.report.filter((l) => !/ready|cloned|already/i.test(l));
  return (
    <div
      className={`mx-6 mt-4 rounded-xl border px-4 py-3 text-xs space-y-1 ${
        status.state === "running"
          ? "border-[var(--accent)] bg-[var(--accent-soft)]"
          : failed.length
            ? "border-red-400/60 bg-red-500/10"
            : "border-emerald-500/50 bg-emerald-500/10"
      }`}
    >
      <div className="flex items-center gap-2 font-semibold">
        {status.state === "running" ? (
          <>
            <Loader2 className="w-3.5 h-3.5 animate-spin" /> Setting up the agents&apos; workspaces (a sandbox takes about a
            minute)…
          </>
        ) : failed.length ? (
          <>Workspaces set up, {failed.length} with a problem (Code → Set up retries)</>
        ) : (
          <>Workspaces ready</>
        )}
        {status.state === "done" && (
          <button onClick={() => setHidden(true)} className="ml-auto p-0.5 cursor-pointer" title="Hide">
            <X className="w-3.5 h-3.5" />
          </button>
        )}
      </div>
      {status.report.map((line, i) => (
        <div key={i} className="font-mono text-[11px] break-all">
          {line}
        </div>
      ))}
    </div>
  );
}
