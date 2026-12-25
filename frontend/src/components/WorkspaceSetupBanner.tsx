"use client";

import { useEffect, useState } from "react";
import { Loader2, X } from "lucide-react";
import { SetupSteps, useSetupStatus } from "@/components/SetupSteps";

/** A new project's setup (Jenkins, the pipeline merge request, sandboxes...) after the creation form was left. */
export function WorkspaceSetupBanner({ projectId }: { projectId: string }) {
  const { status, retry } = useSetupStatus(projectId);
  const [hidden, setHidden] = useState(false);
  useEffect(() => setHidden(false), [projectId]);

  if (hidden || !status || status.state === "none") return null;
  const done = status.steps.filter((s) => s.state === "done" || s.state === "skipped").length;
  return (
    <div
      className={`mx-6 mt-4 rounded-xl border px-4 py-3 space-y-2 ${
        status.state === "running"
          ? "border-[var(--accent)] bg-[var(--accent-soft)]"
          : status.state === "failed"
            ? "border-red-400/60 bg-red-500/10"
            : "border-emerald-500/50 bg-emerald-500/10"
      }`}
    >
      <div className="flex items-center gap-2 text-xs font-semibold">
        {status.state === "running" && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
        {status.state === "running"
          ? `Setting up the project: ${done} of ${status.steps.length} steps done`
          : status.state === "failed"
            ? "Project set up, with a step that failed"
            : "Project set up"}
        {status.state !== "running" && (
          <button onClick={() => setHidden(true)} className="ml-auto p-0.5 cursor-pointer" title="Hide">
            <X className="w-3.5 h-3.5" />
          </button>
        )}
      </div>
      <SetupSteps status={status} onRetry={retry} compact />
    </div>
  );
}
