"use client";

import { useEffect, useRef, useState } from "react";
import { api, type LiveEvent, type LiveItem, type LiveRun, type ThreadMessage } from "@/lib/api";

/** A run that ended without its message arriving (e.g. the message went to another thread) is dropped after this. */
const ENDED_RUN_MS = 8000;

function update(runs: LiveRun[], id: string, change: (r: LiveRun) => LiveRun): LiveRun[] {
  return runs.map((r) => (r.run === id ? change(r) : r));
}

function withItems(r: LiveRun, change: (items: LiveItem[]) => LiveItem[]): LiveRun {
  return { ...r, items: change(r.items) };
}

/**
 * What the agents are doing in the thread right now: the runs (tool calls and text as they come), and the messages
 * saved meanwhile (handed to onMessage). The stream reconnects by itself and starts again from a snapshot.
 */
export function useThreadLive(projectId: string, threadKey: string, onMessage: (m: ThreadMessage) => void): LiveRun[] {
  const [runs, setRuns] = useState<LiveRun[]>([]);
  const message = useRef(onMessage);
  message.current = onMessage;

  useEffect(() => {
    setRuns([]);
    const timers: ReturnType<typeof setTimeout>[] = [];
    const source = new EventSource(api.threadLiveUrl(projectId, threadKey));
    source.onmessage = (e) => {
      const ev = JSON.parse(e.data) as LiveEvent;
      switch (ev.type) {
        case "snapshot":
          setRuns(ev.runs);
          break;
        case "run_start": {
          const { type: _type, ...run } = ev;
          setRuns((rs) => (rs.some((r) => r.run === run.run) ? rs : [...rs, run]));
          break;
        }
        case "model_start":
          setRuns((rs) => update(rs, ev.run, (r) => withItems(r, (it) => [...it, { kind: "text", text: "" }])));
          break;
        case "text":
        case "thinking": {
          const kind = ev.type;
          setRuns((rs) =>
            update(rs, ev.run, (r) =>
              withItems(r, (it) => {
                const last = it[it.length - 1];
                return last?.kind === kind
                  ? [...it.slice(0, -1), { kind, text: last.text + ev.delta }]
                  : [...it, { kind, text: ev.delta }];
              }),
            ),
          );
          break;
        }
        case "rethink":
          setRuns((rs) =>
            update(rs, ev.run, (r) =>
              withItems(r, (it) => {
                const from = it.findLastIndex((x) => x.kind === "tool") + 1;
                return [...it.slice(0, from), ...it.slice(from).map((x) => (x.kind === "text" ? { kind: "thinking" as const, text: x.text } : x))];
              }),
            ),
          );
          break;
        case "step_start":
          setRuns((rs) =>
            update(rs, ev.run, (r) =>
              withItems(r, (it) => [...it, { kind: "tool", tool: ev.tool, hint: ev.hint, running: true }]),
            ),
          );
          break;
        case "step":
          setRuns((rs) =>
            update(rs, ev.run, (r) =>
              withItems(r, (it) => {
                const i = it.findLastIndex((x) => x.kind === "tool" && x.running);
                const done: LiveItem = { kind: "tool", tool: ev.tool, hint: i >= 0 && it[i].kind === "tool" ? it[i].hint : "",
                  running: false, summary: ev.summary, ok: ev.ok, output: ev.output, images: ev.images };
                return i >= 0 ? [...it.slice(0, i), done, ...it.slice(i + 1)] : [...it, done];
              }),
            ),
          );
          break;
        case "run_end":
          if (ev.error) {
            setRuns((rs) => rs.filter((r) => r.run !== ev.run)); // no message follows
          } else {
            setRuns((rs) => update(rs, ev.run, (r) => ({ ...r, ended: true })));
            timers.push(setTimeout(() => setRuns((rs) => rs.filter((r) => r.run !== ev.run)), ENDED_RUN_MS));
          }
          break;
        case "message":
          if (ev.message.sender_type === "agent") {
            // The saved message takes the place of the run that wrote it.
            setRuns((rs) => rs.filter((r) => !(r.ended && r.role === ev.message.role)));
          }
          message.current(ev.message);
          break;
      }
    };
    return () => {
      source.close();
      timers.forEach(clearTimeout);
    };
  }, [projectId, threadKey]);

  return runs;
}

/** Messages in order, without duplicates; a saved human message replaces the copy shown while it was being sent. */
export function mergeMessages(prev: ThreadMessage[], incoming: ThreadMessage[]): ThreadMessage[] {
  let out = prev;
  for (const m of incoming) {
    if (out.some((x) => x.id === m.id)) continue;
    if (m.sender_type === "human") {
      const local = out.findIndex((x) => x.id.startsWith("local-") && x.content === m.content);
      if (local >= 0) {
        out = [...out.slice(0, local), m, ...out.slice(local + 1)];
        continue;
      }
    }
    out = [...out, m];
  }
  return out;
}
