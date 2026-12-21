"use client";

import { useCallback, useEffect, useState } from "react";
import { ArrowRight, CheckCircle2, CircleDashed, ExternalLink, Loader2, RefreshCw, Rocket, XCircle } from "lucide-react";
import { api, type DeployBuild, type DeployStatus, type Project } from "@/lib/api";

const ENV_STYLE: Record<string, string> = {
  dev: "border-sky-400/60 bg-sky-500/5",
  staging: "border-amber-400/60 bg-amber-500/5",
  production: "border-red-400/60 bg-red-500/5",
};

const HOW: Record<string, string> = {
  dev: "Automatic: every merge to main → Jenkins CI tests, builds and pushes the image → ArgoCD deploys it.",
  staging: "A human approves → the DEVOPS agent starts the Jenkins release job (dev → staging) → ArgoCD.",
  production: "A human asks for production → the DEVOPS agent releases staging → production → ArgoCD.",
};

function BuildRow({ b }: { b: DeployBuild }) {
  const icon =
    b.result === "SUCCESS" ? <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500" />
    : b.result === "RUNNING" ? <Loader2 className="w-3.5 h-3.5 text-sky-500 animate-spin" />
    : b.result ? <XCircle className="w-3.5 h-3.5 text-red-500" />
    : <CircleDashed className="w-3.5 h-3.5 text-[var(--text-muted)]" />;
  const when = b.timestamp ? new Date(b.timestamp).toLocaleTimeString() : "";
  return (
    <a href={b.url} target="_blank" rel="noreferrer"
       className="flex items-center gap-2.5 px-3 py-2 text-xs hover:bg-[var(--surface-subtle)]">
      {icon}
      <span className="font-mono text-[11px] text-[var(--text-muted)] w-44 truncate">{b.job}</span>
      <span className="font-semibold flex-1 truncate">{b.name}</span>
      <span className={b.result === "SUCCESS" ? "text-emerald-600 dark:text-emerald-400 font-bold" : b.result === "RUNNING" ? "text-sky-600 font-bold" : "text-red-500 font-bold"}>
        {b.result || "QUEUED"}
      </span>
      <span className="text-[var(--text-muted)] w-20 text-right">{when}</span>
    </a>
  );
}

export function DeployView({ project }: { project: Project }) {
  const [status, setStatus] = useState<DeployStatus | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      setStatus(await api.getDeploy(project.id));
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [project.id]);

  useEffect(() => {
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [load]);

  if (status && !status.configured) {
    return (
      <div className="p-8 text-sm text-[var(--text-muted)]">
        This project has no deploy pipeline yet. See <code>infra/deploy/README.md</code>.
      </div>
    );
  }

  return (
    <div className="p-6 space-y-5 max-w-6xl">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold flex items-center gap-2"><Rocket className="w-5 h-5" /> Deployments — {project.name}</h1>
          <p className="text-xs text-[var(--text-muted)] mt-1 max-w-3xl">
            Jenkins tests and builds every merge and changes the version in the GitOps repository; ArgoCD makes each
            environment match it. No agent deploys with a shell, and staging/production move only after a human approves.
          </p>
        </div>
        <div className="flex gap-2 shrink-0">
          <button onClick={load} className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold cursor-pointer">
            <RefreshCw className="w-3.5 h-3.5" /> Refresh
          </button>
          {status?.jenkins_url && (
            <a href={status.jenkins_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold">
              <ExternalLink className="w-3.5 h-3.5" /> Jenkins
            </a>
          )}
          {status?.argocd_url && (
            <a href={status.argocd_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold">
              <ExternalLink className="w-3.5 h-3.5" /> ArgoCD
            </a>
          )}
        </div>
      </div>

      {error && <div className="text-xs text-red-500">{error}</div>}

      <div className="flex items-stretch gap-2">
        {(status?.envs ?? []).map((e, i) => (
          <div key={e.name} className="flex items-stretch gap-2 flex-1">
            {i > 0 && <ArrowRight className="w-5 h-5 self-center text-[var(--text-muted)] shrink-0" />}
            <div data-env={e.name} className={`flex-1 rounded-xl border-2 p-4 space-y-2 ${ENV_STYLE[e.name] ?? "border-[var(--border)]"}`}>
              <div className="flex items-center justify-between">
                <span className="text-sm font-bold uppercase tracking-wide">{e.name}</span>
                <span className={`text-[11px] font-bold ${e.ok ? "text-emerald-600 dark:text-emerald-400" : "text-red-500"}`}>
                  {e.ok ? "● healthy" : "● down"}
                </span>
              </div>
              <div className="text-[11px] text-[var(--text-muted)]">running version</div>
              <div className="font-mono text-2xl font-bold" data-version>{e.version || "—"}</div>
              <a href={e.url} target="_blank" rel="noreferrer" className="text-[11px] font-mono text-[var(--accent)] break-all">{e.url}</a>
              <p className="text-[11px] text-[var(--text-muted)] leading-snug pt-1">{HOW[e.name]}</p>
            </div>
          </div>
        ))}
      </div>

      <div className="rounded-xl border border-[var(--border)] bg-[var(--surface)]">
        <div className="px-3 py-2 border-b border-[var(--border)] text-xs font-bold">Latest Jenkins builds</div>
        {(status?.builds ?? []).length === 0 ? (
          <div className="px-3 py-3 text-xs text-[var(--text-muted)]">No builds yet.</div>
        ) : (
          <div className="divide-y divide-[var(--border)]">
            {status!.builds.map((b) => <BuildRow key={`${b.job}-${b.number}`} b={b} />)}
          </div>
        )}
      </div>
    </div>
  );
}
