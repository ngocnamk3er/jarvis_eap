"use client";

import { useCallback, useEffect, useState } from "react";
import {
  ArrowRight, CheckCircle2, CircleDashed, ExternalLink, Loader2, Lock, Plus, RefreshCw, Rocket, Save, Settings2,
  ShieldCheck, Trash2, XCircle,
} from "lucide-react";
import {
  api, type DeployBuild, type DeployEnv, type DeployStatus, type EnvSettings, type Member, type Project, type RoleType,
} from "@/lib/api";

const APPROVER_CHOICES: RoleType[] = ["TECH_LEAD", "PO", "PM", "DEVOPS"];

type EnvDraft = EnvSettings & { name: string };

function errText(e: unknown): string {
  const raw = e instanceof Error ? e.message : String(e);
  try {
    const d = JSON.parse(raw).detail;
    return typeof d === "string" ? d : raw;
  } catch {
    return raw;
  }
}

function envStyle(e: DeployEnv): string {
  if (e.protected) return "border-red-400/60 bg-red-500/5";
  if (e.auto_deploy) return "border-sky-400/60 bg-sky-500/5";
  return "border-amber-400/60 bg-amber-500/5";
}

function how(e: DeployEnv, docker: boolean, own: boolean): string {
  const ci = own ? "the platform tests and builds the image" : `Jenkins CI tests, builds${docker ? "" : " and pushes"} the image`;
  if (e.auto_deploy)
    return `Automatic: every merge to main → ${ci} → ${docker ? "the platform runs it in Docker" : "ArgoCD deploys it"}.`;
  return e.protected
    ? `${e.approver_roles.join(" or ")} approves the version here, then @devops releases ${e.promote_from} → ${e.name}.`
    : `A human asks @devops → ${own ? "the platform" : "Jenkins release job"} (${e.promote_from} → ${e.name}) → ${docker ? "Docker" : "ArgoCD"}.`;
}

const RUNTIME_STYLE: Record<string, string> = {
  running: "text-[var(--text-muted)]",
  waiting: "text-amber-600 dark:text-amber-400",
  restarting: "text-amber-600 dark:text-amber-400",
  error: "text-red-500",
};

function BuildRow({ b, projectId }: { b: DeployBuild; projectId: string }) {
  const [log, setLog] = useState<string | null>(null);
  const icon =
    b.result === "SUCCESS" ? <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500" />
    : b.result === "RUNNING" ? <Loader2 className="w-3.5 h-3.5 text-sky-500 animate-spin" />
    : b.result ? <XCircle className="w-3.5 h-3.5 text-red-500" />
    : <CircleDashed className="w-3.5 h-3.5 text-[var(--text-muted)]" />;
  const when = b.timestamp ? new Date(b.timestamp).toLocaleTimeString() : "";
  const row = (
    <>
      {icon}
      <span className="font-mono text-[11px] text-[var(--text-muted)] w-44 truncate">{b.job}</span>
      <span className="font-semibold flex-1 truncate" title={b.detail}>{b.name}{b.detail ? ` · ${b.detail}` : ""}</span>
      <span className={b.result === "SUCCESS" ? "text-emerald-600 dark:text-emerald-400 font-bold" : b.result === "RUNNING" ? "text-sky-600 font-bold" : "text-red-500 font-bold"}>
        {b.result || "QUEUED"}
      </span>
      <span className="text-[var(--text-muted)] w-20 text-right">{when}</span>
    </>
  );
  const cls = "flex items-center gap-2.5 px-3 py-2 text-xs hover:bg-[var(--surface-subtle)]";
  if (b.url)
    return <a href={b.url} target="_blank" rel="noreferrer" className={cls}>{row}</a>;
  // the platform's own CI: its log opens here
  return (
    <div>
      <button className={`${cls} w-full text-left cursor-pointer`} data-build={b.number}
              onClick={async () => setLog(log === null ? (await api.getBuild(projectId, b.number)).log || "(no log)" : null)}>
        {row}
      </button>
      {log !== null && (
        <pre className="mx-3 mb-2 max-h-80 overflow-auto rounded-lg bg-[var(--bg)] p-2 font-mono text-[10px] leading-relaxed whitespace-pre-wrap" data-build-log>
          {log}
        </pre>
      )}
    </div>
  );
}

function EnvCard({ e, member, busy, docker, own, onApprove, onRevoke }: {
  e: DeployEnv; member: Member; busy: boolean; docker: boolean; own: boolean; onApprove: () => void; onRevoke: () => void;
}) {
  const approver = e.approver_roles.includes(member.role);
  const rolling = e.target_version && e.version && e.target_version !== e.version;
  return (
    <div data-env={e.name} className={`min-w-[220px] flex-1 rounded-xl border-2 p-4 space-y-2 ${envStyle(e)}`}>
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm font-bold uppercase tracking-wide flex items-center gap-1.5">
          {e.protected && <Lock className="w-3.5 h-3.5 text-red-500" />}{e.name}
        </span>
        <span className={`text-[11px] font-bold ${e.ok ? "text-emerald-600 dark:text-emerald-400" : "text-red-500"}`}>
          {e.ok ? "● healthy" : "● down"}
        </span>
      </div>
      <div className="flex flex-wrap gap-1 text-[10px] font-semibold">
        <span className="rounded bg-[var(--surface-subtle)] px-1.5 py-0.5">
          {e.auto_deploy ? "CI after merge" : `from ${e.promote_from}`}
        </span>
        {e.qa && <span className="rounded bg-emerald-500/10 text-emerald-700 dark:text-emerald-400 px-1.5 py-0.5">QA</span>}
        {e.replicas > 1 && <span className="rounded bg-[var(--surface-subtle)] px-1.5 py-0.5">{e.replicas} replicas</span>}
      </div>
      <div className="text-[11px] text-[var(--text-muted)]">running version</div>
      <div className="font-mono text-2xl font-bold" data-version>{e.version || "—"}</div>
      {rolling && <div className="text-[11px] text-sky-600">rolling out {e.target_version}…</div>}
      <a href={e.url} target="_blank" rel="noreferrer" className="text-[11px] font-mono text-[var(--accent)] break-all">{e.url}</a>
      {e.runtime && (
        <div className={`text-[10px] leading-snug break-all ${RUNTIME_STYLE[e.runtime.state] ?? ""}`} data-runtime={e.runtime.state}>
          Docker: {e.runtime.detail}
        </div>
      )}
      {e.ready_version && (
        <div className="text-[11px]">
          <span className="font-mono font-bold">{e.ready_version}</span> ready from {e.promote_from}
        </div>
      )}
      {e.protected && (
        e.approval ? (
          <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/5 px-2 py-1.5 text-[11px] space-y-1" data-approval>
            <div className="flex items-center gap-1 font-semibold text-emerald-700 dark:text-emerald-400">
              <ShieldCheck className="w-3.5 h-3.5" /> {e.approval.version} approved by {e.approval.member_name}
            </div>
            <div className="text-[var(--text-muted)]">
              until {new Date(e.approval.expires_at).toLocaleTimeString()} · ask @devops to release {e.name}
            </div>
            {approver && (
              <button onClick={onRevoke} disabled={busy} className="text-red-500 font-semibold cursor-pointer disabled:opacity-50">
                Withdraw
              </button>
            )}
          </div>
        ) : e.ready_version ? (
          approver ? (
            <button onClick={onApprove} disabled={busy} data-approve
                    className="w-full inline-flex items-center justify-center gap-1.5 rounded-lg bg-red-600 text-white px-2 py-1.5 text-[11px] font-bold cursor-pointer disabled:opacity-50">
              <ShieldCheck className="w-3.5 h-3.5" /> Approve release of {e.ready_version}
            </button>
          ) : (
            <div className="text-[11px] text-[var(--text-muted)]">Needs approval by {e.approver_roles.join(" or ")}</div>
          )
        ) : null
      )}
      <p className="text-[11px] text-[var(--text-muted)] leading-snug pt-1">{how(e, docker, own)}</p>
    </div>
  );
}

const EMPTY: EnvDraft = {
  name: "", promote_from: "", auto_deploy: false, qa: false, protected: false, approver_roles: [], replicas: 1,
};

function EnvForm({ value, names, onChange, fixedName, noReplicas }: {
  value: EnvDraft; names: string[]; fixedName?: boolean; noReplicas?: boolean; onChange: (v: EnvDraft) => void;
}) {
  const set = (patch: Partial<EnvDraft>) => onChange({ ...value, ...patch });
  const source = value.auto_deploy ? "__ci" : value.promote_from;
  const input = "rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1 text-xs";
  return (
    <div className="flex flex-wrap items-center gap-3 text-xs">
      {fixedName ? (
        <span className="font-bold uppercase w-28">{value.name}</span>
      ) : (
        <input value={value.name} onChange={(ev) => set({ name: ev.target.value.toLowerCase() })}
               placeholder="name, e.g. uat" className={`${input} w-28 font-mono`} data-field="name" />
      )}
      <label className="flex items-center gap-1">
        gets versions
        <select value={source} className={input} data-field="source"
                onChange={(ev) => ev.target.value === "__ci"
                  ? set({ auto_deploy: true, promote_from: "" })
                  : set({ auto_deploy: false, promote_from: ev.target.value })}>
          <option value="__ci">from CI after each merge</option>
          {names.filter((n) => n !== value.name).map((n) => <option key={n} value={n}>released from {n}</option>)}
          {!value.auto_deploy && !value.promote_from && <option value="">— choose —</option>}
        </select>
      </label>
      {!noReplicas && (
        <label className="flex items-center gap-1">
          replicas
          <input type="number" min={1} max={5} value={value.replicas} className={`${input} w-14`}
                 onChange={(ev) => set({ replicas: Number(ev.target.value) || 1 })} />
        </label>
      )}
      <label className="flex items-center gap-1 cursor-pointer">
        <input type="checkbox" checked={value.qa} onChange={(ev) => set({ qa: ev.target.checked })} /> QA here
      </label>
      <label className="flex items-center gap-1 cursor-pointer">
        <input type="checkbox" checked={value.protected} data-field="protected"
               onChange={(ev) => set({ protected: ev.target.checked,
                                       approver_roles: ev.target.checked && !value.approver_roles.length ? ["TECH_LEAD"] : value.approver_roles })} />
        protected
      </label>
      {value.protected && (
        <span className="flex items-center gap-2">
          approved by
          {APPROVER_CHOICES.map((r) => (
            <label key={r} className="flex items-center gap-0.5 cursor-pointer">
              <input type="checkbox" checked={value.approver_roles.includes(r)}
                     onChange={(ev) => set({ approver_roles: ev.target.checked
                       ? [...value.approver_roles, r] : value.approver_roles.filter((x) => x !== r) })} />
              {r}
            </label>
          ))}
        </span>
      )}
    </div>
  );
}

function settingsOf(e: DeployEnv): EnvDraft {
  return { name: e.name, promote_from: e.promote_from, auto_deploy: e.auto_deploy, qa: e.qa, protected: e.protected,
           approver_roles: e.approver_roles, replicas: e.replicas };
}

function ManageEnvs({ project, member, envs, canManage, docker, onChanged }: {
  project: Project; member: Member; envs: DeployEnv[]; canManage: boolean; docker: boolean;
  onChanged: (note: string) => void;
}) {
  const rollout = docker ? "the platform" : "ArgoCD";
  const [edits, setEdits] = useState<Record<string, EnvDraft>>({});
  const [draft, setDraft] = useState<EnvDraft>({ ...EMPTY, promote_from: envs[0]?.name ?? "" });
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const names = envs.map((e) => e.name);

  const run = async (key: string, fn: () => Promise<string>) => {
    setBusy(key);
    setError("");
    try {
      onChanged(await fn());
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy("");
    }
  };

  const dropEdit = (name: string) => setEdits((cur) => {
    const next = { ...cur };
    delete next[name];
    return next;
  });

  return (
    <div className="rounded-xl border border-[var(--border)] bg-[var(--surface)]" data-manage-envs>
      <div className="px-3 py-2 border-b border-[var(--border)] text-xs font-bold flex items-center gap-2">
        <Settings2 className="w-3.5 h-3.5" /> Environments
        <span className="font-normal text-[var(--text-muted)]">
          Adding one writes overlays/&lt;name&gt; to the GitOps repository; {docker
            ? "the platform starts its Docker container within seconds"
            : "ArgoCD brings it up within a minute"}. Removing one deletes what it deployed.
          {!canManage && ` Only TECH_LEAD, DEVOPS or a maintainer can change them (you are ${member.role}).`}
        </span>
      </div>
      <div className="divide-y divide-[var(--border)]">
        {envs.map((e) => {
          const v = edits[e.name] ?? settingsOf(e);
          const dirty = JSON.stringify(v) !== JSON.stringify(settingsOf(e));
          return (
            <div key={e.name} className="px-3 py-2 flex items-center gap-3" data-env-row={e.name}>
              <div className="flex-1">
                <EnvForm noReplicas={docker} value={v} names={names} fixedName onChange={(nv) => setEdits({ ...edits, [e.name]: nv })} />
              </div>
              <span className="text-[11px] font-mono text-[var(--text-muted)]">:{e.node_port}</span>
              <button disabled={!canManage || !dirty || !!busy}
                      onClick={() => run(`save-${e.name}`, async () => {
                        const body: Partial<EnvSettings> = { ...v };
                        delete (body as Partial<EnvDraft>).name;
                        const out = await api.updateEnvironment(project.id, member.id, e.name, body);
                        dropEdit(e.name);
                        return `${e.name} saved${out.gitops_commit ? ` (GitOps ${out.gitops_commit})` : ""}.`;
                      })}
                      className="inline-flex items-center gap-1 rounded-md border border-[var(--border)] px-2 py-1 text-xs font-semibold cursor-pointer disabled:opacity-40">
                {busy === `save-${e.name}` ? <Loader2 className="w-3 h-3 animate-spin" /> : <Save className="w-3 h-3" />} Save
              </button>
              <button disabled={!canManage || !!busy}
                      onClick={() => {
                        if (!window.confirm(`Remove ${e.name}? ${docker ? "The platform removes its container" : "ArgoCD deletes everything deployed there"}.`)) return;
                        run(`rm-${e.name}`, async () => {
                          const out = await api.removeEnvironment(project.id, member.id, e.name);
                          return `${e.name} removed (GitOps ${out.gitops_commit}).`;
                        });
                      }}
                      className="inline-flex items-center gap-1 rounded-md border border-red-400/50 text-red-500 px-2 py-1 text-xs font-semibold cursor-pointer disabled:opacity-40">
                {busy === `rm-${e.name}` ? <Loader2 className="w-3 h-3 animate-spin" /> : <Trash2 className="w-3 h-3" />} Remove
              </button>
            </div>
          );
        })}
        <div className="px-3 py-2 flex items-center gap-3 bg-[var(--surface-subtle)]" data-add-env>
          <div className="flex-1"><EnvForm noReplicas={docker} value={draft} names={names} onChange={setDraft} /></div>
          <button disabled={!canManage || !draft.name || !!busy}
                  onClick={() => run("add", async () => {
                    const out = await api.addEnvironment(project.id, member.id, draft);
                    setDraft({ ...EMPTY, promote_from: names[0] ?? "" });
                    return `${out.environment.name} added at ${out.version} on ${out.environment.url} (GitOps ${out.gitops_commit}); ${rollout} is bringing it up.`;
                  })}
                  className="inline-flex items-center gap-1 rounded-md bg-[var(--accent)] text-white px-2.5 py-1 text-xs font-bold cursor-pointer disabled:opacity-40">
            {busy === "add" ? <Loader2 className="w-3 h-3 animate-spin" /> : <Plus className="w-3 h-3" />} Add environment
          </button>
        </div>
      </div>
      {error && <div className="px-3 py-2 text-xs text-red-500 border-t border-[var(--border)]" data-error>{error}</div>}
    </div>
  );
}

export function DeployView({ project, member }: { project: Project; member: Member }) {
  const [status, setStatus] = useState<DeployStatus | null>(null);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [manage, setManage] = useState(false);

  const load = useCallback(async () => {
    try {
      setStatus(await api.getDeploy(project.id));
      setError("");
    } catch (e) {
      setError(errText(e));
    }
  }, [project.id]);

  useEffect(() => {
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [load]);

  const act = async (fn: () => Promise<string>) => {
    setBusy(true);
    setError("");
    try {
      setNote(await fn());
      await load();
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  };

  if (status && !status.configured) {
    return (
      <div className="p-8 text-sm text-[var(--text-muted)]">
        This project has no deploy pipeline yet. See <code>infra/deploy/README.md</code>.
      </div>
    );
  }

  const envs = status?.envs ?? [];
  const docker = status?.cd === "docker";
  const own = status?.ci === "builtin";
  const canManage = (status?.manager_roles ?? []).includes(member.role) || member.is_maintainer;

  return (
    <div className="p-6 space-y-5 max-w-7xl">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold flex items-center gap-2"><Rocket className="w-5 h-5" /> Deployments — {project.name}</h1>
          <p className="text-xs text-[var(--text-muted)] mt-1 max-w-3xl">
            {own ? "The platform" : "Jenkins"} tests and builds every merge and changes the version in the GitOps repository;{" "}
            {docker ? "the platform makes each environment's Docker container on this machine" : "ArgoCD makes each environment"} match it. No agent deploys with a shell; an environment released from another moves only when a
            human asks @devops, and a protected one only with an approval for that exact version.
          </p>
        </div>
        <div className="flex gap-2 shrink-0">
          <button onClick={() => setManage(!manage)} data-toggle-manage
                  className={`inline-flex items-center gap-1.5 rounded-lg border border-[var(--border)] px-3 py-1.5 text-xs font-semibold cursor-pointer ${manage ? "bg-[var(--surface-subtle)]" : "bg-[var(--surface)]"}`}>
            <Settings2 className="w-3.5 h-3.5" /> Environments
          </button>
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

      {error && <div className="text-xs text-red-500" data-error>{error}</div>}
      {note && <div className="text-xs text-emerald-600 dark:text-emerald-400" data-note>{note}</div>}

      <div className="flex flex-wrap items-stretch gap-2">
        {envs.map((e, i) => (
          <div key={e.name} className="flex items-stretch gap-2 flex-1">
            {i > 0 && <ArrowRight className="w-5 h-5 self-center text-[var(--text-muted)] shrink-0" />}
            <EnvCard e={e} member={member} busy={busy} docker={docker} own={own}
                     onApprove={() => act(async () => {
                       const a = await api.approveRelease(project.id, member.id, e.name);
                       return `Approved ${a.version} for ${e.name}. Ask @devops to release ${e.name}.`;
                     })}
                     onRevoke={() => act(async () => {
                       await api.revokeApproval(project.id, member.id, e.name);
                       return `Approval for ${e.name} withdrawn.`;
                     })} />
          </div>
        ))}
      </div>

      {manage && status && (
        <ManageEnvs project={project} member={member} envs={envs} canManage={canManage} docker={docker}
                    onChanged={(n) => { setNote(n); load(); }} />
      )}

      <div className="rounded-xl border border-[var(--border)] bg-[var(--surface)]">
        <div className="px-3 py-2 border-b border-[var(--border)] text-xs font-bold">{own ? "Latest builds (the platform's own CI)" : "Latest Jenkins builds"}</div>
        {(status?.builds ?? []).length === 0 ? (
          <div className="px-3 py-3 text-xs text-[var(--text-muted)]">No builds yet.</div>
        ) : (
          <div className="divide-y divide-[var(--border)]">
            {status!.builds.map((b) => <BuildRow key={`${b.job}-${b.number}`} b={b} projectId={project.id} />)}
          </div>
        )}
      </div>
    </div>
  );
}
