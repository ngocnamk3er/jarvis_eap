"use client";

import { useEffect, useState } from "react";
import { Plus, Plug, Puzzle, Save, Trash2 } from "lucide-react";
import {
  api,
  type AgentConfig,
  type McpServer,
  type Member,
  type ServerItem,
} from "@/lib/api";

interface Props {
  activeMember: Member;
  agentConfig: AgentConfig | undefined;
  servers: ServerItem[];
  onAgentSaved: () => Promise<void>;
}

export function AgentStudio({ activeMember, agentConfig, servers, onAgentSaved }: Props) {
  const [displayName, setDisplayName] = useState(agentConfig?.display_name || "");
  const [model, setModel] = useState(agentConfig?.model || "deepseek/deepseek-v4-flash");
  const [prompt, setPrompt] = useState(agentConfig?.system_prompt || "");
  const [defaultServerId, setDefaultServerId] = useState(agentConfig?.default_server_id || "");
  const [savedMsg, setSavedMsg] = useState("");

  const [mcps, setMcps] = useState<McpServer[]>([]);
  const [showAddMcp, setShowAddMcp] = useState(false);
  const [newName, setNewName] = useState("");
  const [newCategory, setNewCategory] = useState("Custom");
  const [newUrl, setNewUrl] = useState("");
  const [newDesc, setNewDesc] = useState("");
  const [pingResult, setPingResult] = useState<Record<string, string>>({});
  type AuthMode = "bearer" | "basic" | "query";
  const [authDraft, setAuthDraft] = useState<Record<string, { mode: AuthMode; username: string; token: string }>>({});
  const emptyAuth = { mode: "bearer" as AuthMode, username: "", token: "" };
  const savedAuth = (m: McpServer) => !!m.headers.Authorization || Object.keys(m.headers).some((k) => k.startsWith("?"));

  useEffect(() => {
    setDisplayName(agentConfig?.display_name || "");
    setModel(agentConfig?.model || "deepseek/deepseek-v4-flash");
    setPrompt(agentConfig?.system_prompt || "");
    setDefaultServerId(agentConfig?.default_server_id || "");
    setSavedMsg("");
  }, [agentConfig]);

  async function loadMcps() {
    const list = await api.listMcps(activeMember.id);
    setMcps(list);
  }

  useEffect(() => {
    loadMcps().catch(console.error);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeMember.id]);

  async function handleSaveAgent() {
    if (!agentConfig) return;
    await api.updateAgent(agentConfig.id, {
      display_name: displayName,
      model,
      system_prompt: prompt,
      default_server_id: defaultServerId || null,
    });
    setSavedMsg("Saved!");
    await onAgentSaved();
  }

  async function handleToggleMcp(m: McpServer) {
    await api.updateMcp(m.id, { enabled: !m.enabled });
    await loadMcps();
  }

  async function handleUpdateMcpUrl(m: McpServer, url: string) {
    await api.updateMcp(m.id, { url });
    await loadMcps();
  }

  async function handleSaveAuth(m: McpServer) {
    const a = authDraft[m.id] || emptyAuth;
    const auth =
      !a.token ? { type: "none" as const }
      : a.mode === "query" ? { type: "query" as const, token: a.token, param: a.username || "userToken" }
      : a.mode === "basic" ? { type: "basic" as const, username: a.username, token: a.token }
      : { type: "bearer" as const, token: a.token };
    await api.updateMcp(m.id, { auth });
    setAuthDraft((prev) => ({ ...prev, [m.id]: { ...emptyAuth, mode: a.mode } }));
    setPingResult((prev) => ({ ...prev, [m.id]: a.token ? "Credentials saved on the server." : "Credentials removed." }));
    await loadMcps();
  }

  async function handleDiscover(m: McpServer) {
    const res = await api.discoverMcp(m.id);
    setPingResult((prev) => ({ ...prev, [m.id]: res.detail }));
    await loadMcps();
  }

  async function handleAddMcp(e: React.FormEvent) {
    e.preventDefault();
    if (!newName.trim()) return;
    await api.createMcp({
      member_id: activeMember.id,
      name: newName.trim(),
      category: newCategory.trim() || "Custom",
      url: newUrl.trim(),
      description: newDesc.trim(),
      enabled: true,
    });
    setNewName("");
    setNewUrl("");
    setNewDesc("");
    setShowAddMcp(false);
    await loadMcps();
  }

  async function handleDeleteMcp(id: string) {
    await api.deleteMcp(id);
    await loadMcps();
  }

  return (
    <div className="p-6 max-w-6xl mx-auto space-y-6">
      <div>
        <h2 className="text-lg font-bold flex items-center gap-2">
          <Puzzle className="w-5 h-5 text-[var(--accent)]" /> My Agent &amp; MCP Studio — {activeMember.name} ({activeMember.role})
        </h2>
        <p className="text-xs text-[var(--text-muted)]">
          Customize your personal role agent, bind your default server, and plug in live HTTP MCP servers for services outside the server (Jira, GitHub, Figma, Penpot...). Commands on the server go through the bash tool.
        </p>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        {/* Left: Agent Profile */}
        <div className="lg:col-span-4 rounded-xl border border-[var(--border)] bg-[var(--surface)] p-5 space-y-3.5 shadow-xs h-fit">
          <div className="flex items-center justify-between">
            <h3 className="font-bold text-sm">Agent Profile</h3>
            <span className="text-[11px] font-bold px-2 py-0.5 rounded-full bg-[var(--accent-soft)] text-[var(--accent)]">
              Role: {activeMember.role}
            </span>
          </div>

          <div className="space-y-1">
            <label className="text-xs font-semibold text-[var(--text-muted)]">Display Name</label>
            <input
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              className="w-full rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs"
            />
          </div>

          <div className="space-y-1">
            <label className="text-xs font-semibold text-[var(--text-muted)]">LLM Model</label>
            <select
              value={model}
              onChange={(e) => setModel(e.target.value)}
              className="w-full rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs"
            >
              <option value="deepseek/deepseek-v4-flash">DeepSeek V4 Flash (OpenRouter)</option>
              <option value="deepseek/deepseek-v4-pro">DeepSeek V4 Pro (OpenRouter)</option>
              <option value="deepseek/deepseek-v4.1-flash">DeepSeek V4.1 Flash — sees images (OpenRouter)</option>
              <option value="internal/vllm-qwen-coder">Internal vLLM / Self-hosted</option>
            </select>
          </div>

          <div className="space-y-1">
            <label className="text-xs font-semibold text-[var(--text-muted)]">Default Execution Server</label>
            <select
              value={defaultServerId}
              onChange={(e) => setDefaultServerId(e.target.value)}
              className="w-full rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs"
            >
              {servers.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name} ({s.exec_mode})
                </option>
              ))}
            </select>
          </div>

          <div className="space-y-1">
            <label className="text-xs font-semibold text-[var(--text-muted)]">Role System Prompt</label>
            <textarea
              rows={5}
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              className="w-full rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs leading-relaxed"
            />
          </div>

          <div className="flex items-center justify-between pt-1">
            <span className="text-xs text-emerald-600 dark:text-emerald-400 font-semibold">{savedMsg}</span>
            <button
              onClick={handleSaveAgent}
              className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--accent)] text-white px-4 py-2 text-xs font-semibold hover:opacity-90 cursor-pointer"
            >
              <Save className="w-3.5 h-3.5" /> Save Profile
            </button>
          </div>
        </div>

        {/* Right: MCP Server List */}
        <div className="lg:col-span-8 space-y-3">
          <div className="flex items-center justify-between">
            <h3 className="font-bold text-sm">
              Configured MCP Tools ({mcps.filter((m) => m.enabled).length}/{mcps.length} enabled)
            </h3>
            <button
              onClick={() => setShowAddMcp((v) => !v)}
              className="inline-flex items-center gap-1 rounded-lg border border-[var(--border)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold hover:border-[var(--accent)] cursor-pointer"
            >
              <Plus className="w-3.5 h-3.5" /> Add Custom MCP
            </button>
          </div>

          {showAddMcp && (
            <form
              onSubmit={handleAddMcp}
              className="rounded-xl border border-[var(--border)] bg-[var(--surface)] p-4 grid grid-cols-1 md:grid-cols-2 gap-3"
            >
              <input
                required
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                placeholder="MCP Name (e.g. Penpot MCP)"
                className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs"
              />
              <input
                value={newCategory}
                onChange={(e) => setNewCategory(e.target.value)}
                placeholder="Category (Design / Code / QA / Infra)"
                className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs"
              />
              <input
                value={newUrl}
                onChange={(e) => setNewUrl(e.target.value)}
                placeholder="Streamable HTTP MCP URL (optional, e.g. http://localhost:3100/mcp)"
                className="md:col-span-2 rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs font-mono"
              />
              <input
                value={newDesc}
                onChange={(e) => setNewDesc(e.target.value)}
                placeholder="Short description of what this MCP does..."
                className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs"
              />
              <button
                type="submit"
                className="rounded-lg bg-[var(--accent)] text-white text-xs font-semibold px-4 py-2 cursor-pointer"
              >
                Add MCP Server
              </button>
            </form>
          )}

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {mcps.map((m) => (
              <div
                key={m.id}
                className={`rounded-xl border p-4 space-y-2.5 transition ${
                  m.enabled
                    ? "border-blue-400/60 bg-[var(--surface)] shadow-xs"
                    : "border-[var(--border)] bg-[var(--surface-subtle)]/50 opacity-75"
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="font-bold text-sm">{m.name}</span>
                      <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-[var(--surface-subtle)] text-[var(--text-muted)]">
                        {m.category}
                      </span>
                    </div>
                    <p className="text-xs text-[var(--text-muted)] mt-0.5">{m.description}</p>
                  </div>
                  <div className="flex items-center gap-1.5">
                    <button
                      onClick={() => handleToggleMcp(m)}
                      className={`px-2.5 py-1 rounded-full text-[11px] font-bold cursor-pointer ${
                        m.enabled
                          ? "bg-[var(--accent)] text-white"
                          : "bg-[var(--surface-subtle)] border border-[var(--border)] text-[var(--text-muted)]"
                      }`}
                    >
                      {m.enabled ? "ON" : "OFF"}
                    </button>
                    <button
                      onClick={() => handleDeleteMcp(m.id)}
                      title="Delete MCP"
                      className="p-1 text-[var(--text-muted)] hover:text-red-500 cursor-pointer"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>

                <div className="flex gap-1.5">
                  <input
                    defaultValue={m.url}
                    onBlur={(e) => e.target.value !== m.url && handleUpdateMcpUrl(m, e.target.value)}
                    placeholder="Optional live MCP URL (http://.../mcp)"
                    className="flex-1 rounded-md border border-[var(--border)] bg-[var(--bg)] px-2.5 py-1 text-[11px] font-mono"
                  />
                  <button
                    onClick={() => handleDiscover(m)}
                    title="Discover MCP tools via JSON-RPC"
                    className="inline-flex items-center gap-1 rounded-md border border-[var(--border)] bg-[var(--bg)] px-2 py-1 text-[11px] font-semibold hover:border-[var(--accent)] cursor-pointer"
                  >
                    <Plug className="w-3 h-3" /> Ping
                  </button>
                </div>

                {m.url && (
                  <div className="flex gap-1.5 items-center">
                    <select
                      value={authDraft[m.id]?.mode ?? "bearer"}
                      onChange={(e) => setAuthDraft((p) => ({ ...p, [m.id]: { ...(p[m.id] || emptyAuth), mode: e.target.value as AuthMode } }))}
                      title="How the server expects the credential"
                      className="rounded-md border border-[var(--border)] bg-[var(--bg)] px-1.5 py-1 text-[11px]"
                    >
                      <option value="bearer">Bearer</option>
                      <option value="basic">Basic</option>
                      <option value="query">URL param</option>
                    </select>
                    {(authDraft[m.id]?.mode ?? "bearer") !== "bearer" && (
                      <input
                        value={authDraft[m.id]?.username ?? ""}
                        onChange={(e) => setAuthDraft((p) => ({ ...p, [m.id]: { ...(p[m.id] || emptyAuth), username: e.target.value } }))}
                        placeholder={authDraft[m.id]?.mode === "query" ? "userToken" : "user"}
                        className="w-24 rounded-md border border-[var(--border)] bg-[var(--bg)] px-2 py-1 text-[11px] font-mono"
                      />
                    )}
                    <input
                      type="password"
                      autoComplete="off"
                      value={authDraft[m.id]?.token ?? ""}
                      onChange={(e) => setAuthDraft((p) => ({ ...p, [m.id]: { ...(p[m.id] || emptyAuth), token: e.target.value } }))}
                      placeholder={savedAuth(m) ? "•••••••• saved — type to replace" : "API token / key"}
                      className="flex-1 rounded-md border border-[var(--border)] bg-[var(--bg)] px-2 py-1 text-[11px] font-mono"
                    />
                    <button
                      onClick={() => handleSaveAuth(m)}
                      className="rounded-md border border-[var(--border)] bg-[var(--bg)] px-2 py-1 text-[11px] font-semibold hover:border-[var(--accent)] cursor-pointer"
                    >
                      Save auth
                    </button>
                  </div>
                )}

                {m.discovered_tools.length > 0 && (
                  <div className="flex flex-wrap gap-1">
                    {m.discovered_tools.map((t) => {
                      const blocked = m.allowed_tools.length > 0 && !m.allowed_tools.includes(t);
                      return (
                        <span
                          key={t}
                          title={blocked ? "Not allowed: agents cannot call this tool" : undefined}
                          className={`font-mono text-[10px] px-1.5 py-0.5 rounded border ${
                            blocked
                              ? "line-through border-red-500/30 text-red-600/70 dark:text-red-300/70"
                              : "bg-[var(--surface-subtle)] border-[var(--border)] text-[var(--text-muted)]"
                          }`}
                        >
                          {t}
                        </span>
                      );
                    })}
                  </div>
                )}
                {m.allowed_tools.length > 0 && (
                  <div className="text-[10px] text-[var(--text-muted)]">
                    Agents may call only the {m.allowed_tools.length} allowed tools; others are blocked by the platform.
                  </div>
                )}

                {pingResult[m.id] && (
                  <div className="text-[11px] text-[var(--text-muted)]">{pingResult[m.id]}</div>
                )}
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
