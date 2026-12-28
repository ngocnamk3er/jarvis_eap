"use client";

import { useState } from "react";
import { Eye, Plus, Server, Terminal, Wifi } from "lucide-react";
import { api, type ServerItem } from "@/lib/api";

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
  const [workDir, setWorkDir] = useState("/workspace/repo");

  const [testLogs, setTestLogs] = useState<Record<string, string>>({});
  const [testingId, setTestingId] = useState<string | null>(null);
  const [previewId, setPreviewId] = useState<string | null>(null);
  const [ports, setPorts] = useState<{ port: number; loopback: boolean }[] | null>(null);
  const [portInput, setPortInput] = useState("5173");
  const [previewMsg, setPreviewMsg] = useState("");

  // Agents run only in sandboxes; rows from before that (local / ssh / docker) are shown but run nothing.
  const sandboxes = servers.filter((s) => s.exec_mode === "sandbox");
  const retired = servers.filter((s) => s.exec_mode !== "sandbox");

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
    await api.createServer({
      project_id: projectId,
      name: name.trim(),
      owner_member_id: ownerId,
      work_dir: workDir.trim() || "/workspace/repo",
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
              {srv.exec_mode === "sandbox" ? "SANDBOX" : `${srv.exec_mode.toUpperCase()} (retired)`}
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
            <Server className="w-5 h-5 text-[var(--accent)]" /> Sandboxes
          </h2>
          <p className="text-xs text-[var(--text-muted)]">
            Every agent works only in its own sandbox (a locked-down container) in the cluster. It clones the project from GitLab and keeps
            its files on a 5 GiB volume. Releases go through Jenkins and ArgoCD, never through a server here.
          </p>
        </div>
        <button
          onClick={() => setShowAdd((v) => !v)}
          className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--accent)] text-white px-3.5 py-2 text-xs font-semibold cursor-pointer"
        >
          <Plus className="w-4 h-4" /> New sandbox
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
            placeholder="Name (e.g. ws-nam-dev-2)"
            className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs"
          />
          <input
            value={workDir}
            onChange={(e) => setWorkDir(e.target.value)}
            placeholder="Working dir (e.g. /workspace/repo)"
            className="rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs font-mono"
          />
          <button
            type="submit"
            className="rounded-lg bg-[var(--accent)] text-white text-xs font-semibold px-4 py-2 cursor-pointer"
          >
            Create sandbox
          </button>
          <p className="md:col-span-3 text-[11px] leading-relaxed text-[var(--text-muted)]">
            Owned by you. The VM is created on first use (or by Code → Set up).
          </p>
        </form>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">{sandboxes.map(renderCard)}</div>

      {retired.length > 0 && (
        <div>
          <h3 className="text-sm font-bold uppercase tracking-wider text-[var(--text-muted)] mb-1">Retired servers</h3>
          <p className="text-xs text-[var(--text-muted)] mb-3">
            Made before agents ran only in sandboxes: they run nothing now. Give their owners a sandbox instead.
          </p>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4 opacity-60">{retired.map(renderCard)}</div>
        </div>
      )}
    </div>
  );
}
