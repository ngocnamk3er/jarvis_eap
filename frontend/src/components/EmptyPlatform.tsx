"use client";

import {
  ArrowRight,
  Bot,
  GitMerge,
  GitPullRequest,
  LayoutGrid,
  Moon,
  Rocket,
  ShieldCheck,
  Sparkles,
  Sun,
  Ticket,
  UserCheck,
  Workflow,
} from "lucide-react";

interface Props {
  dark: boolean;
  onToggleDark: () => void;
  /** Open the new-project form, with a template picked (or none). */
  onCreate: (templateId?: string) => void;
}

const FLOW = [
  { icon: Ticket, label: "Ticket" },
  { icon: Bot, label: "@dev builds" },
  { icon: GitPullRequest, label: "MR + CI" },
  { icon: UserCheck, label: "@reviewer" },
  { icon: GitMerge, label: "You merge" },
  { icon: Rocket, label: "Auto deploy" },
];

const TEMPLATES = [
  {
    id: "dev",
    icon: Workflow,
    title: "Development project",
    blurb: "New GitLab repositories with a starter app, built by the platform itself and deployed to environments on Docker or ArgoCD, all made for you.",
    tools: ["GitLab", "Platform build", "Docker or ArgoCD", "Jira", "Penpot"],
    agents: ["PO", "PM", "BA", "DEV", "REVIEWER", "TESTER", "DEVOPS"],
    tint: "from-blue-500 to-violet-500",
  },
  {
    id: "pv",
    icon: ShieldCheck,
    title: "Product verification",
    blurb: "Point the agents at a running product: they explore it, test it and report what they find.",
    tools: ["A link to test", "Browser", "Security scanner", "Jira"],
    agents: ["TESTER", "PENTEST"],
    tint: "from-emerald-500 to-cyan-500",
  },
];

/** The first screen of a platform with no projects yet. */
export function EmptyPlatform({ dark, onToggleDark, onCreate }: Props) {
  return (
    <div className="relative min-h-screen overflow-hidden">
      {/* Background: soft colour blobs under a fading grid */}
      <div aria-hidden className="pointer-events-none absolute inset-0">
        <div className="jv-blob absolute -top-40 -left-32 h-[32rem] w-[32rem] rounded-full bg-blue-500/30 blur-3xl" />
        <div className="jv-blob jv-blob-2 absolute top-1/3 -right-40 h-[36rem] w-[36rem] rounded-full bg-violet-500/25 blur-3xl" />
        <div className="jv-blob jv-blob-3 absolute -bottom-48 left-1/4 h-[30rem] w-[30rem] rounded-full bg-cyan-400/20 blur-3xl" />
        <div className="jv-grid absolute inset-0" />
      </div>

      <button
        onClick={onToggleDark}
        className="absolute top-4 right-4 z-10 inline-flex items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--surface)]/70 backdrop-blur px-3 py-1.5 text-xs font-semibold hover:border-[var(--accent)] cursor-pointer"
      >
        {dark ? <Sun className="w-3.5 h-3.5" /> : <Moon className="w-3.5 h-3.5" />}
        {dark ? "Light" : "Dark"}
      </button>

      <div className="relative mx-auto flex min-h-screen max-w-5xl flex-col items-center justify-center gap-10 px-6 py-16">
        {/* Hero */}
        <div className="flex flex-col items-center text-center gap-5">
          <div className="relative">
            <div className="absolute inset-0 rounded-2xl bg-gradient-to-br from-blue-600 to-violet-600 blur-xl opacity-60" />
            <div className="relative w-16 h-16 rounded-2xl bg-gradient-to-br from-blue-600 to-violet-600 text-white text-3xl font-extrabold flex items-center justify-center shadow-lg">
              J
            </div>
          </div>
          <span className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border)] bg-[var(--surface)]/70 backdrop-blur px-3 py-1 text-[11px] font-semibold text-[var(--text-muted)]">
            <Sparkles className="w-3 h-3 text-violet-500" /> Jarvis Engineering Platform
          </span>
          <h1 className="text-4xl sm:text-5xl font-extrabold tracking-tight leading-tight">
            Ship software with a{" "}
            <span className="bg-gradient-to-r from-blue-600 via-violet-600 to-cyan-500 bg-clip-text text-transparent">
              team of agents
            </span>
          </h1>
          <p className="max-w-xl text-sm text-[var(--text-muted)]">
            Each agent works in its own sandbox, opens merge requests and asks a person before anything is merged or
            released. Start by creating your first project.
          </p>
        </div>

        {/* Templates */}
        <div className="grid w-full grid-cols-1 gap-4 md:grid-cols-2">
          {TEMPLATES.map((t) => (
            <button
              key={t.id}
              onClick={() => onCreate(t.id)}
              className="group relative text-left rounded-2xl border border-[var(--border)] bg-[var(--surface)]/75 backdrop-blur-md p-5 space-y-3 shadow-sm transition hover:-translate-y-0.5 hover:shadow-xl hover:border-[var(--accent)] cursor-pointer"
            >
              <div className="flex items-center gap-3">
                <div className={`w-10 h-10 rounded-xl bg-gradient-to-br ${t.tint} text-white flex items-center justify-center shadow`}>
                  <t.icon className="w-5 h-5" />
                </div>
                <div className="font-bold text-base">{t.title}</div>
              </div>
              <p className="text-xs text-[var(--text-muted)] leading-relaxed">{t.blurb}</p>
              <div className="flex flex-wrap gap-1.5">
                {t.tools.map((x) => (
                  <span key={x} className="rounded-md bg-[var(--surface-subtle)] px-2 py-0.5 text-[10px] font-semibold">
                    {x}
                  </span>
                ))}
              </div>
              <div className="flex flex-wrap gap-1.5">
                {t.agents.map((a) => (
                  <span key={a} className="rounded-md bg-[var(--accent-soft)] text-[var(--accent)] px-2 py-0.5 text-[10px] font-bold font-mono">
                    {a}
                  </span>
                ))}
              </div>
              <div className="flex items-center gap-1 pt-1 text-xs font-semibold text-[var(--accent)]">
                Create project <ArrowRight className="w-3.5 h-3.5 transition group-hover:translate-x-1" />
              </div>
            </button>
          ))}
        </div>

        {/* How a ticket flows */}
        <div className="w-full rounded-2xl border border-[var(--border)] bg-[var(--surface)]/60 backdrop-blur-md px-5 py-4">
          <div className="mb-3 text-[10px] font-bold uppercase tracking-wider text-[var(--text-muted)]">
            How a ticket gets to production
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {FLOW.map((f, i) => (
              <div key={f.label} className="flex items-center gap-2">
                <div className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--surface-subtle)] px-2.5 py-1.5 text-[11px] font-semibold">
                  <f.icon className="w-3.5 h-3.5 text-[var(--accent)]" /> {f.label}
                </div>
                {i < FLOW.length - 1 && <ArrowRight className="w-3 h-3 text-[var(--text-muted)]" />}
              </div>
            ))}
          </div>
        </div>

        <button
          onClick={() => onCreate()}
          className="inline-flex items-center gap-1.5 text-xs font-semibold text-[var(--text-muted)] hover:text-[var(--accent)] cursor-pointer"
        >
          <LayoutGrid className="w-3.5 h-3.5" /> Compare the templates side by side
        </button>
      </div>
    </div>
  );
}
