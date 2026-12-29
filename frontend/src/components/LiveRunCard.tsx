"use client";

import { useEffect, useState } from "react";
import { Brain, Loader2, Wrench } from "lucide-react";
import type { LiveRun } from "@/lib/api";

/** Tool calls some models write out as text (DeepSeek's <｜DSML｜tool_calls> markup), also while half written. */
const TOOL_MARKUP = /<[｜|]\s*(?:DSML|tool[▁_ ]calls?)[^>]*>[\s\S]*|<[｜|][^>]*$/i;

function elapsed(since: number): string {
  const s = Math.max(0, Math.round(Date.now() / 1000 - since));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
}

/** An agent turn going on: each tool call as it starts and ends, and the model's text as it is written. */
export function LiveRunCard({ run, badge }: { run: LiveRun; badge: Record<string, string> }) {
  const [, tick] = useState(0);
  useEffect(() => {
    if (run.ended) return;
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [run.ended]);

  const items = run.items
    .map((it) => (it.kind === "text" ? { ...it, text: it.text.replace(TOOL_MARKUP, "").trim() } : it))
    .filter((it) => it.kind === "tool" || it.text.trim());
  const last = items[items.length - 1];
  const tools = run.items.filter((i) => i.kind === "tool").length;

  return (
    <div className="rounded-xl border border-dashed border-[var(--accent)]/50 bg-[var(--surface)] p-3.5 mr-4">
      <div className="flex items-center justify-between mb-1.5">
        <div className="flex items-center gap-2">
          <span className={`text-[10px] font-bold px-2 py-0.5 rounded-full ${badge[run.role] || ""}`}>{run.role}</span>
          <span className="text-xs font-bold">{run.name}</span>
          <span className="text-[11px] text-[var(--text-muted)] flex items-center gap-1">
            {run.ended ? "finishing…" : <><Loader2 className="w-3 h-3 animate-spin" /> working</>}
          </span>
        </div>
        <span className="text-[10px] text-[var(--text-muted)]">
          {tools} tool call{tools === 1 ? "" : "s"} · {elapsed(run.started)}
        </span>
      </div>
      {items.length === 0 && <div className="text-[11px] text-[var(--text-muted)]">Thinking…</div>}
      <div className="space-y-2">
        {items.map((it, i) =>
          it.kind === "thinking" ? (
            <Thinking key={i} text={it.text.trim()} live={it === last && !run.ended} />
          ) : it.kind === "text" ? (
            <div
              key={i}
              className={`text-xs leading-relaxed whitespace-pre-wrap ${it === last ? "" : "text-[var(--text-muted)]"}`}
            >
              {it.text}
              {it === last && !run.ended && <span className="inline-block w-1.5 h-3 ml-0.5 align-middle bg-[var(--accent)] animate-pulse" />}
            </div>
          ) : (
            <div key={i} className="rounded-lg border border-[var(--border)] bg-[var(--surface-subtle)] p-2 font-mono text-[11px]">
              <div className="flex items-center justify-between gap-2 font-sans">
                <span className="font-semibold text-[var(--accent)] flex items-center gap-1.5 min-w-0">
                  {it.running ? <Loader2 className="w-3 h-3 shrink-0 animate-spin" /> : <Wrench className="w-3 h-3 shrink-0" />}
                  <span className="truncate">
                    {it.running ? (
                      <>
                        {it.tool} <span className="font-mono font-normal text-[var(--text-muted)]">{it.hint}</span>
                      </>
                    ) : (
                      it.summary || it.tool
                    )}
                  </span>
                </span>
                {!it.running && (
                  <span className={it.ok ? "text-emerald-600 dark:text-emerald-400 font-bold" : "text-red-500 font-bold"}>
                    {it.ok ? "OK" : "ERR"}
                  </span>
                )}
              </div>
              {!it.running && it.output && (
                <details className="mt-1">
                  <summary className="cursor-pointer font-sans text-[10px] text-[var(--text-muted)]">output</summary>
                  <pre className="whitespace-pre-wrap text-[var(--text-muted)] overflow-x-auto max-h-40 mt-1">{it.output}</pre>
                </details>
              )}
              {it.images && it.images.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-2">
                  {it.images.map((src) => (
                    <a key={src} href={src} target="_blank" rel="noreferrer" title="Open the screenshot">
                      {/* eslint-disable-next-line @next/next/no-img-element */}
                      <img src={src} alt="Screenshot taken by the agent" className="max-h-40 rounded-md border border-[var(--border)] bg-white" />
                    </a>
                  ))}
                </div>
              )}
            </div>
          ),
        )}
      </div>
    </div>
  );
}

/** The model's thinking: while it goes on, its latest lines in a small box; once the model moved on, folded away. */
export function Thinking({ text, live }: { text: string; live: boolean }) {
  const label = (
    <span className="flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wide">
      <Brain className="w-3 h-3" /> {live ? "Thinking" : `Thought · ${text.length.toLocaleString()} chars`}
    </span>
  );
  if (live) {
    return (
      <div className="text-[var(--text-muted)]">
        {label}
        <div className="mt-1 max-h-28 overflow-hidden flex flex-col-reverse border-l-2 border-[var(--border)] pl-2">
          <div className="text-[11px] italic leading-relaxed whitespace-pre-wrap">
            {text}
            <span className="inline-block w-1.5 h-3 ml-0.5 align-middle bg-[var(--text-muted)] animate-pulse" />
          </div>
        </div>
      </div>
    );
  }
  return (
    <details className="text-[var(--text-muted)]">
      <summary className="cursor-pointer list-none">{label}</summary>
      <div className="mt-1 max-h-60 overflow-y-auto border-l-2 border-[var(--border)] pl-2 text-[11px] italic leading-relaxed whitespace-pre-wrap">
        {text}
      </div>
    </details>
  );
}
