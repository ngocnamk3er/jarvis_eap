"use client";

import { useEffect, useMemo, useState } from "react";
import { Check, CheckCircle2, ChevronLeft, ChevronRight, Loader2, Lock, Plug, PlugZap, Plus, Trash2, X, XCircle } from "lucide-react";
import { SetupSteps, useSetupStatus } from "@/components/SetupSteps";
import {
  api,
  type EnvDraft,
  type PipelinePreview,
  type Project,
  type ProjectTemplate,
  type RoleType,
  type TemplateField,
  type TemplateProvider,
  type ToolCheck,
} from "@/lib/api";

interface Props {
  onClose: () => void;
  onCreated: (project: Project) => void;
  /** Open with this template already picked, at the Project step. */
  initialTemplate?: string;
}

type StepId = "template" | "project" | "tools" | "pipeline" | "agents" | "review";
const STEP_LABELS: Record<StepId, string> = {
  template: "Template", project: "Project", tools: "Tools", pipeline: "Pipeline", agents: "Agents", review: "Review",
};

const input = "w-full rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs";

const ENV_NAME = /^[a-z][a-z0-9-]{1,18}[a-z0-9]$/;

/** What is wrong with a pipeline, in words; "" when it is fine. The server checks the rest. */
function envProblem(envs: EnvDraft[]): string {
  const names = envs.map((e) => e.name);
  for (const e of envs) {
    if (!ENV_NAME.test(e.name)) return `Environment '${e.name}': 3-20 lowercase letters, digits or '-'`;
    if (names.filter((n) => n === e.name).length > 1) return `Environment '${e.name}' is there twice`;
    if (!e.auto_deploy && !names.includes(e.promote_from)) return `${e.name}: pick where its versions come from`;
    if (e.protected && e.approver_roles.length === 0) return `${e.name}: a protected environment needs an approver`;
  }
  if (envs.length && !envs.some((e) => e.auto_deploy)) return "At least one environment must be deployed by CI";
  if (envs.filter((e) => e.qa).length > 1) return "Only one environment is where QA happens";
  return "";
}

function fill(text: string, key: string): string {
  return text.replaceAll("{key}", key.toLowerCase()).replaceAll("{KEY}", key.toUpperCase());
}

/** Creating a project from a template. The tools picked here are fixed for the project's life. */
export function NewProjectWizard({ onClose, onCreated, initialTemplate }: Props) {
  const [templates, setTemplates] = useState<ProjectTemplate[]>([]);
  const [step, setStep] = useState(0);
  const [templateId, setTemplateId] = useState("");
  const [name, setName] = useState("");
  const [key, setKey] = useState("");
  const [description, setDescription] = useState("");
  const [fields, setFields] = useState<Record<string, string>>({});
  const [providers, setProviders] = useState<Record<string, string>>({}); // slot -> provider id ("" = none)
  const [values, setValues] = useState<Record<string, Record<string, string>>>({}); // slot -> field -> value
  const [agents, setAgents] = useState<Record<string, { on: boolean; owner: string; email: string }>>({});
  const [people, setPeople] = useState<Record<string, { name: string; email: string }>>({});
  const [envDrafts, setEnvDrafts] = useState<Record<string, EnvDraft[]>>({}); // slot -> edited pipeline
  const [pipeValues, setPipeValues] = useState<Record<string, string>>({}); // pipeline field -> value
  const [pipeEdit, setPipeEdit] = useState(false); // the Jenkinsfiles are edited by hand
  const [pipeFiles, setPipeFiles] = useState<Record<string, string>>({}); // path -> edited Jenkinsfile
  const [preview, setPreview] = useState<PipelinePreview | null>(null);
  const [fileTab, setFileTab] = useState("Jenkinsfile");
  const [checks, setChecks] = useState<ToolCheck[] | null>(null);
  const [checking, setChecking] = useState(false);
  const [created, setCreated] = useState<Project | null>(null);
  const { status: setup, retry } = useSetupStatus(created?.id ?? null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api
      .listTemplates()
      .then((ts) => {
        setTemplates(ts);
        const t = ts.find((x) => x.id === initialTemplate);
        if (t) {
          pickTemplate(t);
          setStep(1);
        }
      })
      .catch((e) => setError(String(e)));
  }, []);

  const template = templates.find((t) => t.id === templateId);

  function pickTemplate(t: ProjectTemplate) {
    setTemplateId(t.id);
    setFields({});
    setValues({});
    setEnvDrafts({});
    setPipeValues({});
    setPipeEdit(false);
    setPipeFiles({});
    setChecks(null);
    setProviders(Object.fromEntries(t.slots.map((s) => [s.id, s.required ? s.providers[0].id : (s.default ?? "")])));
    setAgents(Object.fromEntries(t.agents.map((a) => [a.role, { on: a.default || a.required, owner: "", email: "" }])));
    setPeople(Object.fromEntries(t.people.map((p) => [p.role, { name: "", email: "" }])));
    setError("");
  }

  const chosen = (slotId: string): TemplateProvider | undefined =>
    template?.slots.find((s) => s.id === slotId)?.providers.find((p) => p.id === providers[slotId]);

  /** The generated pipeline applies once its tools are picked (Dev: Jenkins as CI). */
  const hasPipeline =
    !!template?.pipeline && Object.entries(template.pipeline.requires).every(([slot, pid]) => providers[slot] === pid);
  const steps: StepId[] = ["template", "project", "tools", ...(hasPipeline ? (["pipeline"] as StepId[]) : []), "agents", "review"];
  const cur: StepId = steps[Math.min(step, steps.length - 1)];
  /** A provider's fields the form asks for: not those the platform fills in for the providers picked (skip_when). */
  const asked = (fs: TemplateField[]) =>
    fs.filter((f) => !Object.entries(f.skip_when ?? {}).some(([slot, pid]) => providers[slot] === pid));
  const pipeFields = asked((template?.pipeline?.fields ?? []).filter((f) => !f.cd_only || !!providers.cd));
  const newRepos = providers.vcs === "gitlab_new";
  const repoGroup = () => {
    const parent = (values.vcs?.parent_group ?? "").trim().replace(/^\/+|\/+$/g, "");
    const k = key.toLowerCase() || "<key>";
    return parent ? `${parent}/${k}` : k;
  };

  /** The MCP servers an agent of this role gets from the tools picked so far. */
  function mcpsFor(role: string): AgentMcp[] {
    return (template?.slots ?? []).flatMap((slot) => {
      const p = chosen(slot.id);
      if (!p?.mcp_name || !p.roles?.includes(role as RoleType)) return [];
      const name =
        p.mcp_name === "{name}"
          ? values[slot.id]?.name || p.fields.find((f) => f.key === "name")?.default || p.label
          : p.mcp_name;
      return [{ name, tool: `${slot.label}: ${p.label}`, readOnly: !!p.read_only, tools: p.mcp_tools ?? [] }];
    });
  }


  /** The pipeline a CD tool starts the project with: the template's, until it is edited here. */
  const envsFor = (slotId: string): EnvDraft[] | undefined => {
    const p = chosen(slotId);
    return p?.environments ? (envDrafts[slotId] ?? p.environments) : undefined;
  };
  const setEnvs = (slotId: string, f: (envs: EnvDraft[]) => EnvDraft[]) =>
    setEnvDrafts((prev) => ({ ...prev, [slotId]: f(prev[slotId] ?? chosen(slotId)?.environments ?? []) }));
  const projectRoles = (): RoleType[] =>
    template ? [...template.agents.filter((a) => agents[a.role]?.on).map((a) => a.role), ...template.people.map((p) => p.role)] : [];

  /** What is still missing on a step, in words; "" when the step is complete. */
  function missing(at: StepId): string {
    if (!template) return at === "template" ? "Pick a template" : "";
    const val = (f: TemplateField, v: string | undefined) => (v ?? fill(f.default, key)).trim();
    if (at === "project") {
      if (name.trim().length < 2) return "Project name is required";
      if (!/^[A-Z][A-Z0-9]{1,15}$/.test(key)) return "Project key: 2-16 letters or digits, starting with a letter";
      const f = template.fields.find((f) => f.required && !val(f, fields[f.key]));
      if (f) return `${f.label} is required`;
    }
    if (at === "tools") {
      for (const slot of template.slots) {
        const p = chosen(slot.id);
        if (!p) {
          if (slot.required) return `${slot.label}: pick a tool`;
          continue;
        }
        const f = asked(p.fields).find((f) => f.required && !val(f, values[slot.id]?.[f.key]));
        if (f) return `${slot.label}: ${f.label} is required`;
        for (const [needSlot, needProvider] of Object.entries(p.requires ?? {})) {
          if (providers[needSlot] !== needProvider) return `${p.label} needs ${needProvider} as ${needSlot.toUpperCase()}`;
        }
        const envs = envsFor(slot.id);
        if (envs) {
          const problem = envProblem(envs);
          if (problem) return problem;
        }
      }
    }
    if (at === "agents") {
      const req = template.agents.find((a) => a.required && !agents[a.role]?.on);
      if (req) return `The ${req.title} agent is required`;
      const roles = projectRoles();
      for (const slot of template.slots) {
        const e = envsFor(slot.id)?.find((e) => e.protected && !e.approver_roles.some((r) => roles.includes(r)));
        if (e) return `Nobody in this project may approve releases to ${e.name}: turn on ${e.approver_roles.join(" or ")}`;
      }
    }
    return "";
  }

  const blocker = missing(cur) || (cur === "pipeline" && preview?.error ? preview.error : "");

  const body = useMemo(() => {
    if (!template) return null;
    const withDefaults = (fs: TemplateField[], vs: Record<string, string> | undefined) =>
      Object.fromEntries(fs.map((f) => [f.key, (vs?.[f.key] ?? fill(f.default, key)).trim()]));
    return {
      template: template.id,
      name: name.trim(),
      key,
      description: description.trim(),
      fields: withDefaults(template.fields, fields),
      slots: Object.fromEntries(
        template.slots
          .filter((s) => providers[s.id])
          .map((s) => [
            s.id,
            {
              provider: providers[s.id],
              values: withDefaults(asked(chosen(s.id)!.fields), values[s.id]),
              ...(envsFor(s.id) ? { environments: envsFor(s.id) } : {}),
            },
          ]),
      ),
      agents: template.agents
        .filter((a) => agents[a.role]?.on)
        .map((a) => ({ role: a.role, owner: agents[a.role].owner.trim(), email: agents[a.role].email.trim() })),
      people: Object.fromEntries(Object.entries(people).map(([r, p]) => [r, { name: p.name.trim(), email: p.email.trim() }])),
      ...(hasPipeline
        ? { pipeline: { values: withDefaults(pipeFields, pipeValues), files: pipeEdit ? pipeFiles : {} } }
        : {}),
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [template, name, key, description, fields, providers, values, agents, people, envDrafts, pipeValues, pipeEdit, pipeFiles]);

  // The files and jobs the pipeline step shows, made by the server from the form as it is.
  useEffect(() => {
    if (!body || !hasPipeline || (cur !== "pipeline" && cur !== "review")) return;
    const t = setTimeout(() => api.previewPipeline(body).then(setPreview).catch((e) => setError(String(e))), 250);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [body, cur]);

  async function runChecks() {
    if (!body) return;
    setChecking(true);
    try {
      setChecks((await api.checkTools(body)).checks);
    } catch (e) {
      setChecks([{ name: "Check", ok: false, detail: String(e) }]);
    } finally {
      setChecking(false);
    }
  }

  async function create() {
    if (!body) return;
    setBusy(true);
    setError("");
    try {
      setCreated(await api.createFromTemplate(body)); // the form now shows the setup, step by step
    } catch (e) {
      const text = String(e).replace(/^Error: /, "");
      try {
        setError(JSON.parse(text).detail ?? text);
      } catch {
        setError(text);
      }
    } finally {
      setBusy(false);
    }
  }

  function fieldInput(f: TemplateField, value: string | undefined, set: (v: string) => void) {
    return (
      <div key={f.key} className="space-y-1">
        <label className="text-[11px] font-semibold text-[var(--text-muted)]">
          {f.label}
          {f.required ? " *" : ""}
        </label>
        <input
          type={f.kind === "secret" ? "password" : "text"}
          value={value ?? fill(f.default, key)}
          onChange={(e) => set(e.target.value)}
          placeholder={fill(f.placeholder, key)}
          autoComplete="off"
          className={`${input} ${f.kind !== "text" ? "font-mono" : ""}`}
        />
        {f.help && <p className="text-[10px] text-[var(--text-muted)]">{f.help}</p>}
      </div>
    );
  }

  function envEditor(slotId: string, envs: EnvDraft[]) {
    const patch = (i: number, change: Partial<EnvDraft>) =>
      setEnvs(slotId, (all) => all.map((e, j) => (j === i ? { ...e, ...change } : e)));
    const approverChoices: RoleType[] = template
      ? [...template.agents.map((a) => a.role), ...template.people.map((p) => p.role)]
      : [];
    const small = "rounded-md border border-[var(--border)] bg-[var(--bg)] px-1.5 py-1 text-[11px]";
    return (
      <div className="space-y-1.5">
        <div className="text-[11px] font-semibold text-[var(--text-muted)]">Environments</div>
        <p className="text-[10px] text-[var(--text-muted)]">
          {chosen(slotId)?.env_help || "Each one gets its own overlay in the GitOps repository."} They all wait for the
          first CI build; after that CI deploys the first one and each release moves a version one step along.
        </p>
        {envs.map((e, i) => (
          <div key={i} className="rounded-lg border border-[var(--border)] p-2 flex flex-wrap items-center gap-2 text-[11px]">
            <input
              value={e.name}
              onChange={(ev) => patch(i, { name: ev.target.value.toLowerCase().replace(/[^a-z0-9-]/g, "") })}
              placeholder="name"
              className={`${small} font-mono w-28`}
            />
            <label className="flex items-center gap-1">
              from
              <select
                value={e.auto_deploy ? "" : e.promote_from}
                onChange={(ev) => patch(i, { auto_deploy: !ev.target.value, promote_from: ev.target.value })}
                className={small}
              >
                <option value="">CI build (after each merge)</option>
                {envs
                  .filter((o, j) => j !== i && o.name)
                  .map((o) => (
                    <option key={o.name} value={o.name}>
                      release from {o.name}
                    </option>
                  ))}
              </select>
            </label>
            <label className="flex items-center gap-1 cursor-pointer">
              <input type="checkbox" checked={e.qa} onChange={(ev) => patch(i, { qa: ev.target.checked })} /> QA here
            </label>
            {chosen(slotId)?.replicas !== false && (
              <label className="flex items-center gap-1">
                replicas
                <input
                  type="number"
                  min={1}
                  max={5}
                  value={e.replicas}
                  onChange={(ev) => patch(i, { replicas: Math.min(5, Math.max(1, Number(ev.target.value) || 1)) })}
                  className={`${small} w-12`}
                />
              </label>
            )}
            <label className="flex items-center gap-1 cursor-pointer">
              <input
                type="checkbox"
                checked={e.protected}
                onChange={(ev) => patch(i, { protected: ev.target.checked, approver_roles: ev.target.checked ? e.approver_roles : [] })}
              />{" "}
              <Lock className="w-3 h-3" /> approval
            </label>
            {e.protected && (
              <span className="flex flex-wrap items-center gap-1.5">
                by
                {approverChoices.map((r) => (
                  <label key={r} className="flex items-center gap-0.5 font-mono cursor-pointer">
                    <input
                      type="checkbox"
                      checked={e.approver_roles.includes(r)}
                      onChange={(ev) =>
                        patch(i, {
                          approver_roles: ev.target.checked ? [...e.approver_roles, r] : e.approver_roles.filter((x) => x !== r),
                        })
                      }
                    />
                    {r}
                  </label>
                ))}
              </span>
            )}
            <button
              onClick={() =>
                setEnvs(slotId, (all) =>
                  all
                    .filter((_, j) => j !== i)
                    // whatever was released from it now comes from where it got its versions
                    .map((o) => (o.promote_from === e.name ? { ...o, promote_from: e.promote_from, auto_deploy: e.auto_deploy } : o)),
                )
              }
              title="Remove this environment"
              className="ml-auto p-1 text-[var(--text-muted)] hover:text-red-600 cursor-pointer"
            >
              <Trash2 className="w-3.5 h-3.5" />
            </button>
          </div>
        ))}
        <button
          onClick={() =>
            setEnvs(slotId, (all) => [
              ...all,
              {
                name: "",
                auto_deploy: all.length === 0,
                promote_from: all.length ? all[all.length - 1].name : "",
                qa: false,
                protected: false,
                approver_roles: [],
                replicas: 1,
              },
            ])
          }
          className="inline-flex items-center gap-1 rounded-lg border border-dashed border-[var(--border)] px-2.5 py-1 text-[11px] font-semibold cursor-pointer hover:border-[var(--accent)]"
        >
          <Plus className="w-3 h-3" /> Add environment
        </button>
      </div>
    );
  }

  const roleTitle = (role: RoleType) => template?.agents.find((a) => a.role === role)?.title ?? role;

  return (
    <div className="fixed inset-0 z-50 bg-black/40 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="w-full max-w-3xl max-h-[90vh] flex flex-col rounded-2xl border border-[var(--border)] bg-[var(--surface)] shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-5 py-3 border-b border-[var(--border)]">
          <div className="font-bold text-sm">
            {created ? `Setting up ${created.name}` : `New project${template ? ` · ${template.name}` : ""}`}
          </div>
          <button onClick={onClose} className="p-1 text-[var(--text-muted)] hover:text-[var(--text)] cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="flex gap-1 px-5 pt-3">
          {(created ? [] : steps).map((s, i) => (
            <div
              key={s}
              className={`flex-1 text-center text-[11px] font-semibold py-1 rounded-md ${
                i === step
                  ? "bg-[var(--accent)] text-white"
                  : i < step
                    ? "bg-[var(--accent-soft)] text-[var(--accent)]"
                    : "bg-[var(--surface-subtle)] text-[var(--text-muted)]"
              }`}
            >
              {i + 1}. {STEP_LABELS[s]}
            </div>
          ))}
        </div>

        <div className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
          {!created && cur === "template" && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {templates.map((t) => (
                <button
                  key={t.id}
                  onClick={() => pickTemplate(t)}
                  className={`text-left rounded-xl border p-4 space-y-2 cursor-pointer transition ${
                    t.id === templateId ? "border-[var(--accent)] bg-[var(--accent-soft)]" : "border-[var(--border)] hover:border-[var(--accent)]"
                  }`}
                >
                  <div className="font-bold text-sm">{t.name}</div>
                  <p className="text-xs text-[var(--text-muted)]">{t.description}</p>
                  <div className="text-[11px]">
                    <span className="font-semibold">Tools: </span>
                    {t.slots.map((s) => s.label + (s.required ? "" : " (optional)")).join(" · ")}
                  </div>
                  <div className="text-[11px]">
                    <span className="font-semibold">Agents: </span>
                    {t.agents.map((a) => a.role).join(", ")}
                  </div>
                </button>
              ))}
            </div>
          )}

          {!created && cur === "project" && template && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div className="space-y-1">
                <label className="text-[11px] font-semibold text-[var(--text-muted)]">Project name *</label>
                <input value={name} onChange={(e) => setName(e.target.value)} className={input} />
              </div>
              <div className="space-y-1">
                <label className="text-[11px] font-semibold text-[var(--text-muted)]">Project key *</label>
                <input
                  value={key}
                  onChange={(e) => setKey(e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, ""))}
                  placeholder="SHOP"
                  className={`${input} font-mono`}
                />
              </div>
              <div className="md:col-span-2 space-y-1">
                <label className="text-[11px] font-semibold text-[var(--text-muted)]">Description</label>
                <input value={description} onChange={(e) => setDescription(e.target.value)} className={input} />
              </div>
              {template.fields.map((f) => fieldInput(f, fields[f.key], (v) => setFields((p) => ({ ...p, [f.key]: v }))))}
              <p className="md:col-span-2 text-[11px] text-[var(--text-muted)]">
                Each agent gets its own sandbox (a container in the cluster), started as the project is created.
              </p>
            </div>
          )}

          {!created && cur === "tools" && template && (
            <div className="space-y-3">
              <p className="text-[11px] text-[var(--text-muted)] flex items-center gap-1.5">
                <Lock className="w-3 h-3" /> The tools are fixed once the project is created; only their credentials can be renewed.
              </p>
              {template.slots.map((slot) => {
                const p = chosen(slot.id);
                return (
                  <div key={slot.id} className="rounded-xl border border-[var(--border)] p-3 space-y-2.5">
                    <div className="flex items-center justify-between gap-2">
                      <div className="font-bold text-xs">
                        {slot.label}
                        {slot.required ? " *" : " (optional)"}
                      </div>
                      <select
                        value={providers[slot.id] ?? ""}
                        onChange={(e) => setProviders((prev) => ({ ...prev, [slot.id]: e.target.value }))}
                        className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-2 py-1.5 text-xs max-w-[60%]"
                      >
                        {!slot.required && <option value="">None</option>}
                        {slot.providers.map((pr) => (
                          <option key={pr.id} value={pr.id}>
                            {pr.label}
                          </option>
                        ))}
                      </select>
                    </div>
                    {p?.help && <p className="text-[10px] text-[var(--text-muted)]">{p.help}</p>}
                    {p?.roles && (
                      <p className="text-[10px] text-[var(--text-muted)]">
                        MCP for: <span className="font-semibold">{p.roles.join(", ")}</span>
                      </p>
                    )}
                    {slot.id === "cd" && p && newRepos && (
                      <p className="text-[10px] text-[var(--text-muted)]">
                        GitOps repository: made by the platform as <span className="font-mono">{repoGroup()}/{key.toLowerCase() || "<key>"}-deploy</span>
                      </p>
                    )}
                    {p && p.fields.length > 0 && (
                      <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                        {asked(p.fields).map((f) =>
                          fieldInput(f, values[slot.id]?.[f.key], (v) =>
                            setValues((prev) => ({ ...prev, [slot.id]: { ...(prev[slot.id] || {}), [f.key]: v } })),
                          ),
                        )}
                      </div>
                    )}
                    {envsFor(slot.id) && envEditor(slot.id, envsFor(slot.id)!)}
                  </div>
                );
              })}
            </div>
          )}

          {!created && cur === "pipeline" && template?.pipeline && (
            <div className="space-y-3">
              {providers.ci === "builtin" ? (
                <p className="text-[11px] text-[var(--text-muted)]">
                  The platform builds the project itself, with Docker on its machine: it tests every merge request head
                  in the test image and, after each merge, tests again, builds the image from the Dockerfile and
                  deploys it. Nothing is added to the repository and no CI server is needed; builds and their logs
                  show in Deployments.
                </p>
              ) : (
                <p className="text-[11px] text-[var(--text-muted)]">
                  Jarvis writes the Jenkinsfiles into the repository (through a merge request a maintainer merges) and makes
                  the Jenkins jobs that read them from <span className="font-mono">{values.vcs?.default_branch || "main"}</span>.
                  The platform starts the merge request test job itself: no GitLab webhook is needed.
                </p>
              )}
              <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                {pipeFields.map((f) => fieldInput(f, pipeValues[f.key], (v) => setPipeValues((p) => ({ ...p, [f.key]: v }))))}
              </div>

              <div className="rounded-xl border border-[var(--border)] p-3 space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <div className="text-xs font-semibold">Connections</div>
                  <button
                    onClick={runChecks}
                    disabled={checking}
                    className="inline-flex items-center gap-1 rounded-lg border border-[var(--border)] px-2.5 py-1 text-[11px] font-semibold cursor-pointer hover:border-[var(--accent)] disabled:opacity-50"
                  >
                    {checking ? <Loader2 className="w-3 h-3 animate-spin" /> : <PlugZap className="w-3 h-3" />} Check connections
                  </button>
                </div>
                {!checks && <div className="text-[11px] text-[var(--text-muted)]">Tries the tokens from the Tools step before anything is made.</div>}
                {checks?.map((c) => (
                  <div key={c.name} className="flex items-start gap-2 text-[11px]">
                    {c.ok ? <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600 shrink-0" /> : <XCircle className="w-3.5 h-3.5 text-red-600 shrink-0" />}
                    <span className="font-semibold">{c.name}</span>
                    <span className={c.ok ? "text-[var(--text-muted)]" : "text-red-600 dark:text-red-400"}>{c.detail}</span>
                  </div>
                ))}
              </div>

              {preview && !preview.error && (
                <>
                  <div className="rounded-xl border border-[var(--border)] p-3 space-y-1.5 text-[11px]">
                    <div className="text-xs font-semibold">{preview.ci === "builtin" ? "Platform builds" : "Jenkins jobs"}</div>
                    {preview.jobs.map((j) => (
                      <div key={j.name} className="flex flex-wrap gap-x-2">
                        <span className="font-mono font-semibold text-[var(--accent)]">{j.name}</span>
                        <span className="text-[var(--text-muted)]">{j.what}</span>
                        {j.file && <span className="font-mono text-[var(--text-muted)]">← {j.file}</span>}
                      </div>
                    ))}
                    {preview.credential && (
                      <div className="text-[var(--text-muted)]">
                        GitLab token stored in Jenkins as credential <span className="font-mono">{preview.credential}</span>.
                      </div>
                    )}
                  </div>

                  <div className="rounded-xl border border-[var(--border)] overflow-hidden">
                    <div className="flex flex-wrap items-center gap-1 border-b border-[var(--border)] bg-[var(--surface-subtle)] px-2 py-1.5">
                      {preview.files.map((f) => (
                        <button
                          key={f.repo + f.path}
                          onClick={() => setFileTab(f.path)}
                          className={`rounded-md px-2 py-0.5 text-[11px] font-mono cursor-pointer ${
                            fileTab === f.path ? "bg-[var(--accent)] text-white" : "hover:bg-[var(--surface)]"
                          }`}
                          title={`${f.repo}/${f.path}`}
                        >
                          {f.path}
                        </button>
                      ))}
                      {preview.ci !== "builtin" && (
                      <label className="ml-auto flex items-center gap-1.5 text-[11px] cursor-pointer">
                        <input
                          type="checkbox"
                          checked={pipeEdit}
                          onChange={(e) => {
                            setPipeEdit(e.target.checked);
                            if (e.target.checked && Object.keys(pipeFiles).length === 0)
                              setPipeFiles(Object.fromEntries(preview.files.filter((f) => f.path.endsWith("Jenkinsfile")).map((f) => [f.path, f.content])));
                          }}
                        />
                        Edit the Jenkinsfiles by hand
                      </label>
                      )}
                    </div>
                    {(() => {
                      const f = preview.files.find((x) => x.path === fileTab) ?? preview.files[0];
                      if (!f) return null;
                      const editable = pipeEdit && f.path.endsWith("Jenkinsfile");
                      return (
                        <div>
                          <div className="px-3 py-1 text-[10px] text-[var(--text-muted)] border-b border-[var(--border)]">
                            {f.repo}/{f.path}
                            {f.if_missing
                              ? " · written with the environments when the GitOps repository has none yet"
                              : ` · through a merge request from ${preview.branch}`}
                          </div>
                          {editable ? (
                            <textarea
                              value={pipeFiles[f.path] ?? f.content}
                              onChange={(e) => setPipeFiles((p) => ({ ...p, [f.path]: e.target.value }))}
                              spellCheck={false}
                              className="w-full h-72 bg-[var(--bg)] p-3 font-mono text-[11px] leading-relaxed outline-none"
                            />
                          ) : (
                            <pre className="h-72 overflow-auto bg-[var(--bg)] p-3 font-mono text-[11px] leading-relaxed">
                              {pipeEdit && pipeFiles[f.path] ? pipeFiles[f.path] : f.content}
                            </pre>
                          )}
                        </div>
                      );
                    })()}
                  </div>
                </>
              )}
              {preview?.error && <div className="text-[11px] text-red-600">{preview.error}</div>}
            </div>
          )}

          {created && (
            <div className="space-y-3">
              {!setup || setup.state === "none" ? (
                <div className="flex items-center gap-2 text-xs text-[var(--text-muted)]">
                  <Loader2 className="w-3.5 h-3.5 animate-spin" /> Starting…
                </div>
              ) : (
                <SetupSteps status={setup} onRetry={retry} />
              )}
            </div>
          )}

          {!created && cur === "agents" && template && (
            <div className="space-y-2">
              {template.agents.map((a) => {
                const st = agents[a.role];
                return (
                  <div key={a.role} className="rounded-xl border border-[var(--border)] p-3 flex flex-wrap items-center gap-2">
                    <label className="flex items-center gap-2 w-60 text-xs font-semibold cursor-pointer">
                      <input
                        type="checkbox"
                        checked={st?.on ?? false}
                        disabled={a.required}
                        onChange={(e) => {
                          const on = e.target.checked;
                          setAgents((p) => ({ ...p, [a.role]: { ...p[a.role], on } }));
                        }}
                      />
                      <span className="font-mono text-[var(--accent)]">{a.role}</span> {a.title}
                    </label>
                    {st?.on && (
                      <>
                        <input
                          value={st.owner}
                          onChange={(e) => setAgents((p) => ({ ...p, [a.role]: { ...p[a.role], owner: e.target.value } }))}
                          placeholder="Person in charge (name)"
                          className="flex-1 min-w-36 rounded-lg border border-[var(--border)] bg-[var(--bg)] px-2.5 py-1.5 text-xs"
                        />
                        <input
                          value={st.email}
                          onChange={(e) => setAgents((p) => ({ ...p, [a.role]: { ...p[a.role], email: e.target.value } }))}
                          placeholder="Email"
                          className="flex-1 min-w-36 rounded-lg border border-[var(--border)] bg-[var(--bg)] px-2.5 py-1.5 text-xs"
                        />
                      </>
                    )}
                    <AgentMcps mcps={mcpsFor(a.role)} on={st?.on ?? false} />
                  </div>
                );
              })}
              {providers.ticket && providers.ticket !== "jira_mock" && (
                <p className="text-[11px] text-amber-700 dark:text-amber-300">
                  With Jira Cloud the agents get no Jira MCP yet: they cannot read or move tickets.
                </p>
              )}
              {template.people.map((p) => (
                <div key={p.role} className="rounded-xl border border-dashed border-[var(--border)] p-3 flex flex-wrap items-center gap-2">
                  <div className="w-60 text-xs font-semibold">
                    <span className="font-mono text-[var(--accent)]">{p.role}</span> {p.title} · person, no agent
                  </div>
                  <input
                    value={people[p.role]?.name ?? ""}
                    onChange={(e) => setPeople((prev) => ({ ...prev, [p.role]: { ...prev[p.role], name: e.target.value } }))}
                    placeholder="Name"
                    className="flex-1 min-w-36 rounded-lg border border-[var(--border)] bg-[var(--bg)] px-2.5 py-1.5 text-xs"
                  />
                  <input
                    value={people[p.role]?.email ?? ""}
                    onChange={(e) => setPeople((prev) => ({ ...prev, [p.role]: { ...prev[p.role], email: e.target.value } }))}
                    placeholder="Email"
                    className="flex-1 min-w-36 rounded-lg border border-[var(--border)] bg-[var(--bg)] px-2.5 py-1.5 text-xs"
                  />
                </div>
              ))}
            </div>
          )}

          {!created && cur === "review" && template && body && (
            <div className="space-y-3 text-xs">
              <div className="rounded-xl border border-[var(--border)] p-3 space-y-1">
                <div>
                  <span className="font-semibold">{body.name}</span> <span className="font-mono">({body.key})</span> · {template.name}
                </div>
                {body.fields.target_url && (
                  <div>
                    Product: <span className="font-mono">{body.fields.target_url}</span>
                    {body.fields.extra_scope && <> · also in scope: <span className="font-mono">{body.fields.extra_scope}</span></>}
                  </div>
                )}
                <div>Workspaces: a sandbox per agent</div>
              </div>
              <div className="rounded-xl border border-[var(--border)] p-3 space-y-1">
                <div className="font-semibold flex items-center gap-1.5">
                  <Lock className="w-3 h-3" /> Tools (fixed)
                </div>
                {template.slots.map((s) => (
                  <div key={s.id}>
                    {s.label}: <span className="font-semibold">{chosen(s.id)?.label ?? "none"}</span>
                    {chosen(s.id)?.roles && <span className="text-[var(--text-muted)]"> → {chosen(s.id)!.roles!.join(", ")}</span>}
                    {s.id === "vcs" && newRepos && (
                      <div className="pl-3 text-[var(--text-muted)]">
                        Made on Create: group <span className="font-mono text-[var(--text)]">{repoGroup()}</span> with{" "}
                        <span className="font-mono text-[var(--text)]">{key.toLowerCase()}</span> (starter app) and{" "}
                        <span className="font-mono text-[var(--text)]">{key.toLowerCase()}-deploy</span>; the setup token is not kept
                      </div>
                    )}
                    {envsFor(s.id)?.length ? (
                      <div className="pl-3 text-[var(--text-muted)]">
                        Environments:{" "}
                        {envsFor(s.id)!.map((e, i) => (
                          <span key={e.name}>
                            {i > 0 && " · "}
                            <span className="font-mono text-[var(--text)]">{e.name}</span>
                            {e.auto_deploy ? " (CI)" : ` (from ${e.promote_from})`}
                            {e.qa ? " QA" : ""}
                            {e.protected ? `, approved by ${e.approver_roles.filter((r) => projectRoles().includes(r)).join("/")}` : ""}
                          </span>
                        ))}
                      </div>
                    ) : null}
                  </div>
                ))}
              </div>
              {hasPipeline && preview && !preview.error && (
                <div className="rounded-xl border border-[var(--border)] p-3 space-y-1">
                  <div className="font-semibold">Pipeline{pipeEdit ? " (Jenkinsfiles edited by hand)" : ""}</div>
                  <div>
                    Jenkins jobs: <span className="font-mono">{preview.jobs.map((j) => j.name).join(", ")}</span>
                  </div>
                  <div className="text-[var(--text-muted)]">
                    Merge request from <span className="font-mono">{preview.branch}</span> with{" "}
                    {preview.files.filter((f) => !f.if_missing).map((f) => f.path).join(", ")}: a maintainer merges it, then CI runs.
                  </div>
                </div>
              )}
              <div className="rounded-xl border border-[var(--border)] p-3 space-y-1">
                <div className="font-semibold">Agents</div>
                {body.agents.map((a) => (
                  <div key={a.role}>
                    <span className="font-mono text-[var(--accent)]">{a.role}</span> {roleTitle(a.role)}
                    {a.owner && <span className="text-[var(--text-muted)]"> · {a.owner}</span>}
                  </div>
                ))}
              </div>
            </div>
          )}

          {error && <div className="rounded-lg border border-red-400/60 bg-red-500/10 px-3 py-2 text-xs text-red-600">{error}</div>}
        </div>

        <div className="flex items-center justify-between gap-3 px-5 py-3 border-t border-[var(--border)]">
          {created ? (
            <>
              <span className="text-[11px] text-[var(--text-muted)]">
                {setup?.state === "running"
                  ? "You can open the project now: the steps go on, and the project page shows them."
                  : setup?.state === "failed"
                    ? "A step failed: Retry it here or later from the project page."
                    : "Done."}
              </span>
              <button
                onClick={() => onCreated(created)}
                className="inline-flex items-center gap-1 rounded-lg bg-[var(--accent)] text-white px-3 py-1.5 text-xs font-semibold cursor-pointer"
              >
                Open project <ChevronRight className="w-3.5 h-3.5" />
              </button>
            </>
          ) : (
            <>
              <button
                onClick={() => setStep((s) => s - 1)}
                disabled={step === 0}
                className="inline-flex items-center gap-1 rounded-lg border border-[var(--border)] px-3 py-1.5 text-xs font-semibold disabled:opacity-40 cursor-pointer"
              >
                <ChevronLeft className="w-3.5 h-3.5" /> Back
              </button>
              <span className="text-[11px] text-[var(--text-muted)] truncate">{blocker}</span>
              {step < steps.length - 1 ? (
                <button
                  onClick={() => setStep((s) => s + 1)}
                  disabled={!!blocker}
                  className="inline-flex items-center gap-1 rounded-lg bg-[var(--accent)] text-white px-3 py-1.5 text-xs font-semibold disabled:opacity-40 cursor-pointer"
                >
                  Next <ChevronRight className="w-3.5 h-3.5" />
                </button>
              ) : (
                <button
                  onClick={create}
                  disabled={busy}
                  className="inline-flex items-center gap-1 rounded-lg bg-[var(--accent)] text-white px-3 py-1.5 text-xs font-semibold disabled:opacity-40 cursor-pointer"
                >
                  <Check className="w-3.5 h-3.5" /> {busy ? "Creating…" : "Create project"}
                </button>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}


type AgentMcp = { name: string; tool: string; readOnly: boolean; tools: string[] };

/** The MCP servers an agent will hold, shown under its row on the Agents step (hover: the tools it may call). */
function AgentMcps({ mcps, on }: { mcps: AgentMcp[]; on: boolean }) {
  return (
    <div className={`basis-full flex flex-wrap items-center gap-1.5 pl-6 text-[10px] ${on ? "" : "opacity-50"}`}>
      <span className="font-semibold uppercase tracking-wider text-[var(--text-muted)]">MCP</span>
      {mcps.length === 0 && <span className="text-[var(--text-muted)]">none (bash in its sandbox only)</span>}
      {mcps.map((m) => (
        <span
          key={m.name}
          title={`${m.tool}\n${m.tools.length ? `Tools: ${m.tools.join(", ")}` : "All the tools the server lists"}`}
          className="inline-flex items-center gap-1 rounded-full border border-[var(--border)] bg-[var(--surface-subtle)] px-2 py-0.5 font-semibold"
        >
          <Plug className="w-3 h-3 text-[var(--accent)]" />
          {m.name}
          <span className="font-normal text-[var(--text-muted)]">
            {m.tools.length === 0
              ? "· all tools"
              : `· ${m.readOnly ? "read-only, " : ""}${m.tools.length} tool${m.tools.length === 1 ? "" : "s"}`}
          </span>
        </span>
      ))}
    </div>
  );
}
