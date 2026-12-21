"use client";

import { useEffect, useState } from "react";
import { CheckCircle2, Link2, PlugZap, Save, XCircle } from "lucide-react";
import { api, type JiraConfig, type JiraMode, type Project, type RoleType } from "@/lib/api";

const ROLES: RoleType[] = ["PO", "PM", "BA", "DEV", "REVIEWER", "TESTER", "DEVOPS"];

const MODES: { id: JiraMode; label: string; hint: string }[] = [
  { id: "mock", label: "Mock Jira", hint: "Issues stored locally, for demos without a Jira." },
  { id: "cloud", label: "Jira Cloud", hint: "https://<site>.atlassian.net · account email + API token." },
  { id: "server", label: "Jira Server / DC", hint: "Self-hosted Jira · Personal Access Token." },
];

interface Props {
  project: Project;
  onSaved: () => void;
}

export function JiraSettings({ project, onSaved }: Props) {
  const [cfg, setCfg] = useState<JiraConfig | null>(null);
  const [token, setToken] = useState("");
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState("");
  const [test, setTest] = useState<{ ok: boolean; detail: string } | null>(null);
  const [testing, setTesting] = useState(false);

  useEffect(() => {
    setCfg(null);
    setTest(null);
    api.getJira(project.id).then(setCfg).catch((e) => setNotice(String(e)));
  }, [project.id]);

  if (!cfg) return <div className="p-6 text-xs text-[var(--text-muted)]">Loading Jira connection... {notice}</div>;

  const set = <K extends keyof JiraConfig>(k: K, v: JiraConfig[K]) => setCfg({ ...cfg, [k]: v });
  const real = cfg.jira_mode !== "mock";

  async function save() {
    if (!cfg) return;
    setSaving(true);
    setNotice("");
    setTest(null);
    try {
      const saved = await api.updateJira(project.id, {
        jira_mode: cfg.jira_mode,
        jira_base_url: cfg.jira_base_url,
        jira_email: cfg.jira_email,
        jira_project_key: cfg.jira_project_key,
        status_map: cfg.status_map,
        ...(token ? { jira_api_token: token } : {}),
      });
      setCfg(saved);
      setToken("");
      setNotice("Saved.");
      onSaved();
    } catch (err) {
      setNotice(`Save failed: ${String(err)}`);
    } finally {
      setSaving(false);
    }
  }

  async function runTest() {
    setTesting(true);
    try {
      setTest(await api.testJira(project.id));
    } catch (err) {
      setTest({ ok: false, detail: String(err) });
    } finally {
      setTesting(false);
    }
  }

  const input = "w-full rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs";

  return (
    <div className="p-6 max-w-4xl mx-auto space-y-5">
      <div>
        <h1 className="text-xl font-bold flex items-center gap-2">
          <Link2 className="w-5 h-5 text-[var(--accent)]" /> Jira Connection — {project.name}
        </h1>
        <p className="text-xs text-[var(--text-muted)] mt-1">
          This project works on one Jira project. The board, the ticket threads and every agent in the project read and
          update Jira through this connection.
        </p>
      </div>

      <div className="rounded-xl border border-[var(--border)] bg-[var(--surface)] p-5 space-y-4 shadow-sm">
        <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5">
          {MODES.map((m) => (
            <button
              key={m.id}
              onClick={() => set("jira_mode", m.id)}
              className={`text-left rounded-lg border p-3 cursor-pointer ${
                cfg.jira_mode === m.id ? "border-[var(--accent)] bg-[var(--accent-soft)]" : "border-[var(--border)] hover:border-[var(--accent)]"
              }`}
            >
              <div className="text-xs font-bold">{m.label}</div>
              <div className="text-[11px] text-[var(--text-muted)] mt-0.5">{m.hint}</div>
            </button>
          ))}
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <label className="space-y-1">
            <span className="text-[11px] font-semibold text-[var(--text-muted)]">Jira project key</span>
            <input
              value={cfg.jira_project_key}
              onChange={(e) => set("jira_project_key", e.target.value.toUpperCase())}
              placeholder="PAY"
              className={`${input} font-mono`}
            />
          </label>
          {real && (
            <label className="space-y-1">
              <span className="text-[11px] font-semibold text-[var(--text-muted)]">Jira base URL</span>
              <input
                value={cfg.jira_base_url}
                onChange={(e) => set("jira_base_url", e.target.value)}
                placeholder={cfg.jira_mode === "cloud" ? "https://your-site.atlassian.net" : "https://jira.company.local"}
                className={`${input} font-mono`}
              />
            </label>
          )}
          {cfg.jira_mode === "cloud" && (
            <label className="space-y-1">
              <span className="text-[11px] font-semibold text-[var(--text-muted)]">Account email (owner of the token)</span>
              <input
                value={cfg.jira_email}
                onChange={(e) => set("jira_email", e.target.value)}
                placeholder="jarvis-bot@company.com"
                className={input}
              />
            </label>
          )}
          {real && (
            <label className="space-y-1">
              <span className="text-[11px] font-semibold text-[var(--text-muted)]">
                {cfg.jira_mode === "cloud" ? "API token" : "Personal Access Token"}
              </span>
              <input
                type="password"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder={cfg.has_token ? "•••••••• saved — type to replace" : "paste token"}
                autoComplete="off"
                className={`${input} font-mono`}
              />
            </label>
          )}
        </div>
        {real && (
          <p className="text-[11px] text-[var(--text-muted)]">
            Use a dedicated service account: everything the agents do in Jira is done as this account. The token is stored
            on the platform server and is never sent back to the browser.
          </p>
        )}
      </div>

      <div className="rounded-xl border border-[var(--border)] bg-[var(--surface)] p-5 space-y-3 shadow-sm">
        <div>
          <h3 className="text-sm font-bold">Status on handoff</h3>
          <p className="text-[11px] text-[var(--text-muted)]">
            When someone tags a role in a ticket thread (e.g. <code>@tester</code>), the ticket moves to this Jira status.
            Leave empty to not move it. The status must be reachable by a transition in your Jira workflow.
          </p>
        </div>
        <div className="grid grid-cols-2 md:grid-cols-3 gap-3">
          {ROLES.map((r) => (
            <label key={r} className="space-y-1">
              <span className="text-[11px] font-bold">@{r.toLowerCase()}</span>
              <input
                value={cfg.status_map[r] ?? ""}
                onChange={(e) => set("status_map", { ...cfg.status_map, [r]: e.target.value })}
                placeholder="(don't move)"
                className={input}
              />
            </label>
          ))}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <button
          onClick={save}
          disabled={saving}
          className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--accent)] text-white px-4 py-2 text-xs font-semibold disabled:opacity-50 cursor-pointer"
        >
          <Save className="w-3.5 h-3.5" /> {saving ? "Saving..." : "Save"}
        </button>
        <button
          onClick={runTest}
          disabled={testing}
          className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--surface)] px-4 py-2 text-xs font-semibold hover:border-[var(--accent)] disabled:opacity-50 cursor-pointer"
        >
          <PlugZap className="w-3.5 h-3.5" /> {testing ? "Testing..." : "Test saved connection"}
        </button>
        {notice && <span className="text-xs text-[var(--text-muted)]">{notice}</span>}
      </div>

      {test && (
        <div
          className={`rounded-lg border p-3 text-xs flex items-start gap-2 ${
            test.ok
              ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
              : "border-red-500/30 bg-red-500/10 text-red-700 dark:text-red-300"
          }`}
        >
          {test.ok ? <CheckCircle2 className="w-4 h-4 shrink-0" /> : <XCircle className="w-4 h-4 shrink-0" />}
          {test.detail}
        </div>
      )}
    </div>
  );
}
