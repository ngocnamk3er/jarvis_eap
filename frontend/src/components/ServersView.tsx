"use client";

import { useState } from "react";
import { CheckCircle2, Eye, Plus, Server, ShieldAlert, Terminal, Wifi } from "lucide-react";
import { api, type ExecMode, type ServerItem } from "@/lib/api";

interface Props {
  projectId: string;
  ownerId: string;
  servers: ServerItem[];
  onRefresh: () => Promise<void>;
  onOpenTerminal: (serverId: string) => void;
}

export function ServersView({ projectId, ownerId, servers, onRefresh, onOpenTerminal }: Props) {
  const [showAdd, setShowAdd] = useState(false);
  const [name, setName] = useState("");
  const [scope, setScope] = useState<"project_env" | "personal">("personal");
  const [envTier, setEnvTier] = useState<"dev" | "test" | "staging" | "production" | "personal">("personal");
  const [execMode, setExecMode] = useState<ExecMode>("ssh");
  const [host, setHost] = useState("10.24.50.30");
  const [username, setUsername] = useState("ubuntu");
  const [sshKeyPath, setSshKeyPath] = useState("~/.ssh/id_ed25519");
  const [dockerContainer, setDockerContainer] = useState("");
  const [workDir, setWorkDir] = useState("/srv/app");

  const [testLogs, setTestLogs] = useState<Record<string, string>>({});
  const [testingId, setTestingId] = useState<string | null>(null);
  const [previewId, setPreviewId] = useState<string | null>(null);
  const [ports, setPorts] = useState<{ port: number; loopback: boolean }[] | null>(null);
  const [portInput, setPortInput] = useState("5173");
  const [previewMsg, setPreviewMsg] = useState("");

  const projectEnvs = servers.filter((s) => s.scope === "project_env");
  const personalServers = servers.filter((s) => s.scope === "personal");

  async function handleTest(srv: ServerItem) {
    setTestingId(srv.id);
    try {
      const res = await api.testServer(srv.id);
      const msg =
        res.exit_code === 0
          ? `Connected (${res.duration_ms}ms): ${res.stdout.trim().replace(/\n/g, " · ")}`
          : `Failed (exit ${res.exit_code}): ${res.stderr.trim() || "unreachable"}`;
      setTestLogs((prev) => ({ ...prev, [srv.id]: msg }));
      await onRefresh();
    } catch (err) {
      setTestLogs((prev) => ({ ...prev, [srv.id]: String(err) }));
    } finally {
      setTestingId(null);
    }
  }

  async function togglePreview(srv: ServerItem) {
    if (previewId === srv.id) {
      setPreviewId(null);
      return;
    }
    setPreviewId(srv.id);
    setPorts(null);
    setPreviewMsg("Looking for web servers in the workspace…");
    try {
      const res = await api.listPorts(srv.id);
      setPorts(res.ports);
      setPreviewMsg(res.ports.length ? "" : "Nothing is listening yet. Start your dev server on 0.0.0.0, e.g. npm run dev -- --host 0.0.0.0");
    } catch (err) {
      setPreviewMsg(String(err));
    }
  }

  async function openPreview(srv: ServerItem, port: number) {
    // Open the tab now (a tab opened after an await is often blocked), then point it at the preview.
    const tab = window.open("about:blank", "_blank");
    try {
      const res = await api.openPreview(srv.id, ownerId, port);
      if (tab) tab.location.href = res.url;
      else window.location.href = res.url;
      setPreviewMsg(`Opened ${res.origin}`);
    } catch (err) {
      tab?.close();
      setPreviewMsg(String(err));
    }
  }

  async function handleAdd(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    const sandbox = execMode === "sandbox";
    await api.createServer({
      project_id: projectId,
      name: name.trim(),
      scope,
      env_tier: scope === "personal" ? "personal" : envTier,
      owner_member_id: scope === "personal" ? ownerId : undefined,
      exec_mode: execMode,
      host: sandbox ? "" : host.trim() || "127.0.0.1",
      username: sandbox ? "sandbox" : username.trim() || "ubuntu",
      ssh_key_path: sshKeyPath.trim(),
      docker_container: dockerContainer.trim(),
      work_dir: sandbox ? workDir.trim() || "/workspace/repo" : workDir.trim() || ".",
      read_only: envTier === "production",
    });
    setName("");
    setShowAdd(false);
    await onRefresh();
  }

  function renderCard(srv: ServerItem) {
    const log = testLogs[srv.id];
    return (
      <div
        key={srv.id}
        className={`rounded-xl border bg-[var(--surface)] p-4 flex flex-col gap-3 shadow-xs ${
          srv.read_only ? "border-red-400/50" : "border-[var(--border)]"
        }`}
      >
        <div className="flex items-start justify-between gap-2">
          <div>
            <div className="flex items-center gap-2">
              <span className="font-bold text-sm">{srv.name}</span>
            </div>
            <div className="text-[11px] text-[var(--text-muted)] mt-0.5">{srv.runtime_stack}</div>
          </div>
          <span
            className={`text-[10px] font-bold px-2 py-0.5 rounded-full uppercase ${
              srv.read_only
                ? "bg-red-500/15 text-red-600 dark:text-red-400"
                : srv.status === "online"
                  ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-400"
                  : "bg-amber-500/15 text-amber-700 dark:text-amber-300"
            }`}
          >
            {srv.read_only ? "GUARDED (RO)" : srv.status}
          </span>
        </div>

        <div className="space-y-1 text-xs font-mono bg-[var(--surface-subtle)]/70 rounded-lg p-2.5 border border-[var(--border)]">
          <div className="flex justify-between">
            <span className="text-[var(--text-muted)] font-sans">Mode</span>
            <span className="font-bold text-[var(--accent)]">
              {srv.exec_mode === "sandbox" ? "SANDBOX (KATA)" : srv.exec_mode.toUpperCase()}
            </span>
          </div>
          <div className="flex justify-between">
            <span className="text-[var(--text-muted)] font-sans">Host</span>
            <span>{srv.exec_mode === "sandbox" ? `jarvis-ws/${srv.host}` : `${srv.username}@${srv.host}:${srv.port}`}</span>
          </div>
          <div className="flex justify-between">
            <span className="text-[var(--text-muted)] font-sans">Workdir</span>
            <span className="truncate max-w-[170px]">{srv.work_dir}</span>
          </div>
        </div>

        {log && (
          <div className="text-[11px] font-mono rounded-lg bg-[var(--bg)] border border-[var(--border)] px-2.5 py-1.5 text-[var(--text-muted)] break-all">
            {log}
          </div>
        )}

        <div className="flex gap-2 mt-auto">
          <button
            onClick={() => handleTest(srv)}
            disabled={testingId === srv.id}
            className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--bg)] px-2.5 py-1.5 text-xs font-semibold hover:border-[var(--accent)] cursor-pointer"
          >
            <Wifi className="w-3.5 h-3.5" /> {testingId === srv.id ? "Testing..." : "Test Connection"}
          </button>
          <button
            onClick={() => onOpenTerminal(srv.id)}
            className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-lg bg-[var(--accent)] text-white px-2.5 py-1.5 text-xs font-semibold hover:opacity-90 cursor-pointer"
          >
            <Terminal className="w-3.5 h-3.5" /> Open Terminal
          </button>
        </div>

        {srv.exec_mode === "sandbox" && (
          <button
            onClick={() => togglePreview(srv)}
            className="inline-flex items-center justify-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--bg)] px-2.5 py-1.5 text-xs font-semibold hover:border-[var(--accent)] cursor-pointer"
          >
            <Eye className="w-3.5 h-3.5" /> Preview
          </button>
        )}
        {previewId === srv.id && (
          <div className="rounded-lg border border-[var(--border)] bg-[var(--bg)] p-2.5 space-y-2 text-[11px]">
            {ports && ports.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {ports.map((p) => (
                  <button
                    key={p.port}
                    onClick={() => openPreview(srv, p.port)}
                    disabled={p.loopback}
                    title={p.loopback ? "Listening on localhost only: restart it with --host 0.0.0.0" : `Open port ${p.port}`}
                    className={`rounded-md px-2 py-1 font-mono font-semibold ${
                      p.loopback
                        ? "border border-dashed border-[var(--border)] text-[var(--text-muted)] cursor-not-allowed"
                        : "bg-[var(--accent)] text-white cursor-pointer hover:opacity-90"
                    }`}
                  >
                    :{p.port}
                    {p.loopback ? " (localhost)" : ""}
                  </button>
                ))}
              </div>
            )}
            <form
              className="flex gap-1.5"
              onSubmit={(e) => {
                e.preventDefault();
                const port = Number(portInput);
                if (port) openPreview(srv, port);
              }}
            >
              <input
                value={portInput}
                onChange={(e) => setPortInput(e.target.value.replace(/[^0-9]/g, ""))}
                className="w-20 rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1 font-mono"
                placeholder="port"
              />
              <button type="submit" className="rounded-md border border-[var(--border)] px-2 py-1 font-semibold cursor-pointer hover:border-[var(--accent)]">
                Open port
              </button>
            </form>
            {previewMsg && <div className="text-[var(--text-muted)] break-all">{previewMsg}</div>}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="p-6 max-w-6xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-bold flex items-center gap-2">
            <Server className="w-5 h-5 text-[var(--accent)]" /> Project Environments &amp; Personal Servers
          </h2>
          <p className="text-xs text-[var(--text-muted)]">
            Real execution targets replacing ephemeral sandboxes. Connect any Linux VM (SSH), Docker container, or local workspace.
          </p>
        </div>
        <button
          onClick={() => setShowAdd((v) => !v)}
          className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--accent)] text-white px-3.5 py-2 text-xs font-semibold cursor-pointer"
        >
          <Plus className="w-4 h-4" /> Register Real Server
        </button>
      </div>

      {showAdd && (
        <form
          onSubmit={handleAdd}
          className="rounded-xl border border-[var(--border)] bg-[var(--surface)] p-4 grid grid-cols-1 md:grid-cols-3 gap-3 shadow-sm"
        >
          <input
            required
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Server Name (e.g. srv-pay-dev-02)"
            className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs"
          />
          <select
            value={scope}
            onChange={(e) => {
              const next = e.target.value as "project_env" | "personal";
              setScope(next);
              if (next !== "personal" && execMode === "sandbox") setExecMode("ssh");
            }}
            className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs"
          >
            <option value="personal">Personal User Server</option>
            <option value="project_env">Project Shared Environment</option>
          </select>
          <select
            value={execMode}
            onChange={(e) => {
              const next = e.target.value as ExecMode;
              setExecMode(next);
              if (next === "sandbox" && !workDir.startsWith("/workspace/")) setWorkDir("/workspace/repo");
            }}
            className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs"
          >
            <option value="ssh">Real Remote Server (SSH)</option>
            <option value="docker">Docker Container (docker exec)</option>
            <option value="local">Local Machine Workspace</option>
            {scope === "personal" && <option value="sandbox">K8s Sandbox (Kata microVM)</option>}
          </select>

          {scope === "project_env" && (
            <select
              value={envTier}
              onChange={(e) => setEnvTier(e.target.value as "dev" | "test" | "staging" | "production")}
              className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs"
            >
              <option value="dev">DEV</option>
              <option value="test">TEST (QA)</option>
              <option value="staging">STAGING</option>
              <option value="production">PRODUCTION (Read-Only Guard)</option>
            </select>
          )}
          {execMode === "sandbox" ? (
            <p className="md:col-span-2 text-[11px] leading-relaxed text-[var(--text-muted)]">
              A Kata microVM in the company cluster, owned by you. It is created on first use (or by Set up workspaces),
              clones the project over HTTP with your own git token, and keeps its files on a 5 GiB volume.
            </p>
          ) : (
            <>
              <input
                value={host}
                onChange={(e) => setHost(e.target.value)}
                placeholder="Host / IP (e.g. 10.24.50.30)"
                className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs font-mono"
              />
              <input
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                placeholder="SSH Username (e.g. ubuntu)"
                className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs font-mono"
              />
            </>
          )}
          {execMode === "ssh" && (
            <input
              value={sshKeyPath}
              onChange={(e) => setSshKeyPath(e.target.value)}
              placeholder="SSH Key Path (e.g. ~/.ssh/id_ed25519)"
              className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs font-mono"
            />
          )}
          {execMode === "docker" && (
            <input
              value={dockerContainer}
              onChange={(e) => setDockerContainer(e.target.value)}
              placeholder="Docker container name"
              className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs font-mono"
            />
          )}
          <input
            value={workDir}
            onChange={(e) => setWorkDir(e.target.value)}
            placeholder={execMode === "sandbox" ? "Working dir (e.g. /workspace/repo)" : "Working dir (e.g. /srv/app)"}
            className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs font-mono"
          />
          <button
            type="submit"
            className="rounded-lg bg-[var(--accent)] text-white text-xs font-semibold px-4 py-2 cursor-pointer"
          >
            Save Server
          </button>
        </form>
      )}

      <div>
        <div className="flex items-center justify-between mb-3">
          <h3 className="text-sm font-bold uppercase tracking-wider text-[var(--text-muted)]">
            4 Project Environments (DEV · TEST · STAGING · PRODUCTION)
          </h3>
          <span className="text-xs text-[var(--text-muted)] flex items-center gap-1">
            <ShieldAlert className="w-3.5 h-3.5 text-red-500" /> Production has read-only command guard
          </span>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
          {projectEnvs.map(renderCard)}
        </div>
      </div>

      <div>
        <div className="flex items-center justify-between mb-3">
          <h3 className="text-sm font-bold uppercase tracking-wider text-[var(--text-muted)]">
            Personal Employee Servers (1 per Member)
          </h3>
          <span className="text-xs text-emerald-600 dark:text-emerald-400 flex items-center gap-1 font-medium">
            <CheckCircle2 className="w-3.5 h-3.5" /> Ready for live command execution
          </span>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
          {personalServers.map(renderCard)}
        </div>
      </div>
    </div>
  );
}
