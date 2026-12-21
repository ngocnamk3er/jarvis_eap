"use client";

import { useCallback, useEffect, useState } from "react";
import {
  CheckCircle2,
  CircleDashed,
  ExternalLink,
  GitBranch,
  GitMerge,
  GitPullRequest,
  PlugZap,
  RefreshCw,
  Save,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { SpecApproval, SpecBadge, specBlock } from "@/components/SpecApproval";
import { api, type CodeConfig, type GitMode, type Member, type MergeRequest, type Project } from "@/lib/api";

interface Props {
  project: Project;
  activeMember: Member;
  onOpenThread: (key: string) => void;
  onChanged: () => void; // a merge changes threads and Jira
}

const PIPELINE: Record<MergeRequest["pipeline"], { label: string; cls: string; icon: React.ReactNode }> = {
  success: { label: "CI passed", cls: "text-emerald-700 dark:text-emerald-300 bg-emerald-500/10", icon: <CheckCircle2 className="w-3 h-3" /> },
  failed: { label: "CI failed", cls: "text-red-700 dark:text-red-300 bg-red-500/10", icon: <XCircle className="w-3 h-3" /> },
  running: { label: "CI running", cls: "text-blue-700 dark:text-blue-300 bg-blue-500/10", icon: <CircleDashed className="w-3 h-3 animate-spin" /> },
  none: { label: "no CI", cls: "text-[var(--text-muted)] bg-[var(--surface-subtle)]", icon: <CircleDashed className="w-3 h-3" /> },
};

const MODES: { id: GitMode; label: string; hint: string }[] = [
  { id: "local", label: "Local repository", hint: "A git repo on the platform server; CI runs the command below. For demos." },
  { id: "gitlab", label: "GitLab", hint: "A GitLab project + a bot token (Developer role). CI = Jenkins commit statuses." },
];

function ReviewBadge({ mr }: { mr: MergeRequest }) {
  if (mr.approved_by.length)
    return <span className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-700 dark:text-emerald-300">approved</span>;
  if (mr.changes_requested)
    return <span className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-amber-500/10 text-amber-700 dark:text-amber-300">changes requested</span>;
  return <span className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-[var(--surface-subtle)] text-[var(--text-muted)]">awaiting review</span>;
}

export function CodeView({ project, activeMember, onOpenThread, onChanged }: Props) {
  const [cfg, setCfg] = useState<CodeConfig | null>(null);
  const [token, setToken] = useState("");
  const [showSettings, setShowSettings] = useState(false);
  const [notice, setNotice] = useState("");
  const [report, setReport] = useState<string[]>([]);
  const [mrs, setMrs] = useState<MergeRequest[]>([]);
  const [listError, setListError] = useState("");
  const [selected, setSelected] = useState<MergeRequest | null>(null);
  const [diff, setDiff] = useState("");
  const [tab, setTab] = useState<"diff" | "notes" | "ci">("diff");
  const [busy, setBusy] = useState("");

  const loadMrs = useCallback(async () => {
    try {
      setMrs(await api.listMrs(project.id));
      setListError("");
    } catch (err) {
      setListError(String(err));
    }
  }, [project.id]);

  useEffect(() => {
    setCfg(null);
    setSelected(null);
    api.getCode(project.id).then(setCfg).catch((e) => setNotice(String(e)));
    loadMrs();
    const t = setInterval(loadMrs, 20000); // gitlab mode: notices merges done in GitLab
    return () => clearInterval(t);
  }, [project.id, loadMrs]);

  async function open(mr: MergeRequest) {
    setSelected(mr);
    setDiff("");
    setTab("diff");
    try {
      const [full, d] = await Promise.all([api.getMr(project.id, mr.iid), api.getMrDiff(project.id, mr.iid)]);
      setSelected(full);
      setDiff(d.diff);
    } catch (err) {
      setDiff(String(err));
    }
  }

  async function run(label: string, fn: () => Promise<void>) {
    setBusy(label);
    setNotice("");
    try {
      await fn();
    } catch (err) {
      setNotice(String(err).replace(/^Error: /, ""));
    } finally {
      setBusy("");
    }
  }

  if (!cfg) return <div className="p-6 text-xs text-[var(--text-muted)]">Loading code settings... {notice}</div>;
  const set = <K extends keyof CodeConfig>(k: K, v: CodeConfig[K]) => setCfg({ ...cfg, [k]: v });
  const input = "w-full rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs font-mono";
  const btn =
    "inline-flex items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold hover:border-[var(--accent)] disabled:opacity-50 cursor-pointer";

  const canMerge = selected && selected.state === "opened" && cfg.git_mode === "local";

  return (
    <div className="p-6 max-w-6xl mx-auto space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold flex items-center gap-2">
            <GitPullRequest className="w-5 h-5 text-[var(--accent)]" /> Code — {project.name}
          </h1>
          <p className="text-xs text-[var(--text-muted)] mt-1 max-w-2xl">
            DEV agents push a branch and open a merge request; CI runs on it; the REVIEWER agent reviews. No agent can merge:{" "}
            <b>{cfg.git_default_branch}</b> is protected and only a maintainer merges. After the merge the ticket waits for
            QA approval.
          </p>
          <div className="text-[11px] font-mono text-[var(--text-muted)] mt-1.5 flex items-center gap-1.5">
            <GitBranch className="w-3 h-3" /> {cfg.git_mode} · {cfg.remote_url || "not configured"}
          </div>
        </div>
        <div className="flex gap-2">
          <button className={btn} onClick={() => run("refresh", loadMrs)} disabled={!!busy}>
            <RefreshCw className="w-3.5 h-3.5" /> Refresh
          </button>
          <button className={btn} onClick={() => setShowSettings((v) => !v)}>
            <PlugZap className="w-3.5 h-3.5" /> Repository settings
          </button>
        </div>
      </div>

      {showSettings && (
        <div className="rounded-xl border border-[var(--border)] bg-[var(--surface)] p-5 space-y-4 shadow-sm">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
            {MODES.map((m) => (
              <button
                key={m.id}
                onClick={() => set("git_mode", m.id)}
                className={`text-left rounded-lg border p-3 cursor-pointer ${
                  cfg.git_mode === m.id ? "border-[var(--accent)] bg-[var(--accent-soft)]" : "border-[var(--border)] hover:border-[var(--accent)]"
                }`}
              >
                <div className="text-xs font-bold">{m.label}</div>
                <div className="text-[11px] text-[var(--text-muted)] mt-0.5">{m.hint}</div>
              </button>
            ))}
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {cfg.git_mode === "gitlab" && (
              <>
                <label className="space-y-1">
                  <span className="text-[11px] font-semibold text-[var(--text-muted)]">GitLab URL</span>
                  <input className={input} value={cfg.git_base_url} placeholder="http://localhost:8929"
                    onChange={(e) => set("git_base_url", e.target.value)} />
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] font-semibold text-[var(--text-muted)]">Project path</span>
                  <input className={input} value={cfg.git_project_path} placeholder="group/repo"
                    onChange={(e) => set("git_project_path", e.target.value)} />
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] font-semibold text-[var(--text-muted)]">Bot access token (api, write_repository)</span>
                  <input className={input} type="password" autoComplete="off" value={token}
                    placeholder={cfg.has_token ? "•••••••• saved — type to replace" : "glpat-..."}
                    onChange={(e) => setToken(e.target.value)} />
                </label>
              </>
            )}
            <label className="space-y-1">
              <span className="text-[11px] font-semibold text-[var(--text-muted)]">Protected default branch</span>
              <input className={input} value={cfg.git_default_branch} onChange={(e) => set("git_default_branch", e.target.value)} />
            </label>
            {cfg.git_mode === "local" && (
              <label className="space-y-1">
                <span className="text-[11px] font-semibold text-[var(--text-muted)]">CI command (run on each MR head)</span>
                <input className={input} value={cfg.ci_command} onChange={(e) => set("ci_command", e.target.value)} />
              </label>
            )}
          </div>
          {cfg.git_mode === "gitlab" && (
            <p className="text-[11px] text-[var(--text-muted)]">
              Give the bot the <b>Developer</b> role and protect <b>{cfg.git_default_branch}</b> (allowed to merge:
              Maintainers, allowed to push: No one), so agents can push branches and open MRs but never merge. Agents&apos;
              git commands use this token, and their shell can read it.
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <button
              className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--accent)] text-white px-3 py-1.5 text-xs font-semibold disabled:opacity-50 cursor-pointer"
              disabled={!!busy}
              onClick={() =>
                run("save", async () => {
                  const saved = await api.updateCode(project.id, {
                    git_mode: cfg.git_mode,
                    git_base_url: cfg.git_base_url,
                    git_project_path: cfg.git_project_path,
                    git_default_branch: cfg.git_default_branch,
                    ci_command: cfg.ci_command,
                    ...(token ? { git_token: token } : {}),
                  });
                  setCfg(saved);
                  setToken("");
                  setNotice("Saved.");
                })
              }
            >
              <Save className="w-3.5 h-3.5" /> Save
            </button>
            <button className={btn} disabled={!!busy}
              onClick={() => run("test", async () => {
                const r = await api.testCode(project.id);
                setNotice(`${r.ok ? "✓" : "✗"} ${r.detail}`);
              })}>
              <PlugZap className="w-3.5 h-3.5" /> Test
            </button>
            <button className={btn} disabled={!!busy}
              onClick={() => run("setup", async () => setReport((await api.setupCode(project.id)).report))}>
              <GitBranch className="w-3.5 h-3.5" /> {busy === "setup" ? "Setting up..." : "Set up server workspaces"}
            </button>
          </div>
          {report.length > 0 && (
            <ul className="text-[11px] font-mono space-y-0.5 text-[var(--text-muted)]">
              {report.map((r) => <li key={r}>• {r}</li>)}
            </ul>
          )}
        </div>
      )}

      {notice && <div className="text-xs rounded-lg border border-[var(--border)] bg-[var(--surface)] px-3 py-2">{notice}</div>}

      <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)] gap-4">
        <div className="rounded-xl border border-[var(--border)] bg-[var(--surface)] divide-y divide-[var(--border)] self-start">
          {listError && <div className="p-3 text-xs text-red-600">{listError}</div>}
          {!listError && mrs.length === 0 && (
            <div className="p-4 text-xs text-[var(--text-muted)]">
              No merge requests yet. Ask the DEV agent in a ticket thread to implement it; it pushes a branch and opens one.
            </div>
          )}
          {mrs.map((mr) => {
            const p = PIPELINE[mr.pipeline];
            return (
              <button
                key={mr.iid}
                onClick={() => open(mr)}
                className={`w-full text-left p-3 space-y-1.5 cursor-pointer hover:bg-[var(--surface-subtle)] ${
                  selected?.iid === mr.iid ? "bg-[var(--accent-soft)]" : ""
                }`}
              >
                <div className="flex items-center gap-2">
                  <span className="font-mono text-[11px] text-[var(--text-muted)]">!{mr.iid}</span>
                  <span className="text-xs font-semibold truncate">{mr.title}</span>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className={`text-[10px] font-bold px-1.5 py-0.5 rounded ${
                    mr.state === "merged" ? "bg-violet-500/10 text-violet-700 dark:text-violet-300" : "bg-[var(--surface-subtle)]"
                  }`}>{mr.state}</span>
                  <span className={`inline-flex items-center gap-1 text-[10px] font-bold px-1.5 py-0.5 rounded ${p.cls}`}>{p.icon}{p.label}</span>
                  {mr.state === "opened" && <ReviewBadge mr={mr} />}
                  {mr.state === "opened" && <SpecBadge mr={mr} />}
                  <span className="font-mono text-[10px] text-[var(--text-muted)] truncate">{mr.source_branch}</span>
                </div>
              </button>
            );
          })}
        </div>

        <div className="rounded-xl border border-[var(--border)] bg-[var(--surface)] p-4 min-h-[320px]">
          {!selected ? (
            <div className="text-xs text-[var(--text-muted)]">Select a merge request to see its diff, CI log and review.</div>
          ) : (
            <div className="space-y-3">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <div className="text-sm font-bold">!{selected.iid} {selected.title}</div>
                  <div className="text-[11px] font-mono text-[var(--text-muted)]">
                    {selected.source_branch} → {selected.target_branch} · {selected.author}
                    {selected.merged_by && ` · merged by ${selected.merged_by}`}
                  </div>
                </div>
                <div className="flex gap-2">
                  {selected.issue_key && (
                    <button className={btn} onClick={() => onOpenThread(selected.issue_key)}>{selected.issue_key} thread</button>
                  )}
                  {selected.url && (
                    <a className={btn} href={selected.url} target="_blank" rel="noreferrer">
                      <ExternalLink className="w-3.5 h-3.5" /> GitLab
                    </a>
                  )}
                  {canMerge && (
                    <button
                      disabled={!!busy || !activeMember.is_maintainer || selected.pipeline !== "success" || !!specBlock(selected)}
                      title={
                        !activeMember.is_maintainer
                          ? `${activeMember.name} is not a maintainer`
                          : selected.pipeline !== "success" ? "CI must pass first"
                          : specBlock(selected) || "Merge into the protected branch"
                      }
                      onClick={() =>
                        run("merge", async () => {
                          const merged = await api.mergeMr(project.id, selected.iid, activeMember.id);
                          setSelected(merged);
                          await loadMrs();
                          onChanged();
                          setNotice(`Merged !${merged.iid}. ${merged.issue_key || "The ticket"} now waits for QA approval in its thread.`);
                        })
                      }
                      className="inline-flex items-center gap-1.5 rounded-lg bg-violet-600 text-white px-3 py-1.5 text-xs font-semibold disabled:opacity-40 cursor-pointer"
                    >
                      <GitMerge className="w-3.5 h-3.5" /> {busy === "merge" ? "Merging..." : "Merge"}
                    </button>
                  )}
                </div>
              </div>
              {selected.state === "opened" && (
                <div className="text-[11px] text-[var(--text-muted)] flex items-center gap-1.5">
                  <ShieldCheck className="w-3.5 h-3.5" />
                  {cfg.git_mode === "gitlab"
                    ? "A maintainer merges this in GitLab; the platform notices the merge on refresh."
                    : activeMember.is_maintainer
                      ? `You (${activeMember.name}) are a maintainer.`
                      : `Only a maintainer can merge. Switch to the maintainer's persona to merge.`}
                </div>
              )}
              <SpecApproval projectId={project.id} mr={selected} activeMember={activeMember}
                            onChanged={(mr) => { setSelected(mr); loadMrs().catch(() => undefined); }} />
              <div className="flex gap-1 border-b border-[var(--border)]">
                {(["diff", "notes", "ci"] as const).map((t) => (
                  <button key={t} onClick={() => setTab(t)}
                    className={`px-3 py-1.5 text-xs font-semibold cursor-pointer ${
                      tab === t ? "border-b-2 border-[var(--accent)] text-[var(--accent)]" : "text-[var(--text-muted)]"
                    }`}>
                    {t === "diff" ? "Changes" : t === "notes" ? `Review (${selected.notes.length})` : `CI: ${selected.pipeline}`}
                  </button>
                ))}
              </div>
              {tab === "diff" && (
                <pre className="text-[11px] leading-relaxed font-mono overflow-auto max-h-[480px] whitespace-pre">
                  {(diff || "Loading...").split("\n").map((line, i) => (
                    <div key={i} className={
                      line.startsWith("+") && !line.startsWith("+++") ? "bg-emerald-500/10 text-emerald-800 dark:text-emerald-300"
                        : line.startsWith("-") && !line.startsWith("---") ? "bg-red-500/10 text-red-800 dark:text-red-300"
                        : line.startsWith("@@") ? "text-[var(--accent)]" : ""
                    }>{line || " "}</div>
                  ))}
                </pre>
              )}
              {tab === "notes" && (
                <div className="space-y-2">
                  {selected.notes.length === 0 && <div className="text-xs text-[var(--text-muted)]">No review yet.</div>}
                  {selected.notes.map((n, i) => (
                    <div key={i} className="rounded-lg border border-[var(--border)] p-2.5 text-xs space-y-1">
                      <div className="flex items-center gap-2">
                        <span className="font-semibold">{n.author}</span>
                        {n.kind !== "comment" && (
                          <span className={`text-[10px] font-bold px-1.5 py-0.5 rounded ${
                            n.kind === "approve" ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                              : n.kind === "request_changes" ? "bg-amber-500/10 text-amber-700 dark:text-amber-300"
                              : "bg-[var(--surface-subtle)]"
                          }`}>{n.kind.replace("_", " ")}</span>
                        )}
                      </div>
                      <div className="whitespace-pre-wrap">{n.body}</div>
                    </div>
                  ))}
                </div>
              )}
              {tab === "ci" && (
                <pre className="text-[11px] font-mono overflow-auto max-h-[480px] whitespace-pre-wrap bg-[var(--surface-subtle)] rounded-lg p-3">
                  {selected.pipeline_log || (cfg.git_mode === "gitlab" ? "CI runs in Jenkins; open the MR in GitLab for the job log." : "No CI run yet.")}
                </pre>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
