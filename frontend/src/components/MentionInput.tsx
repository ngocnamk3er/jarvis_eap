"use client";

import { useMemo, useRef, useState } from "react";
import type { AgentConfig } from "@/lib/api";

/** The tag the backend reads for each role (agent_runner.ROLE_MENTION_MAP), and the other tags it accepts; in the
 * order of the work, which is the order of the list. */
const ROLE_TAG: Record<string, { tag: string; aliases: string[] }> = {
  PO: { tag: "po", aliases: [] },
  PM: { tag: "pm", aliases: [] },
  BA: { tag: "ba", aliases: [] },
  DEV: { tag: "dev", aliases: [] },
  REVIEWER: { tag: "reviewer", aliases: ["review"] },
  TESTER: { tag: "tester", aliases: ["qa"] },
  DEVOPS: { tag: "devops", aliases: ["ops"] },
  PENTEST: { tag: "pentest", aliases: ["security"] },
};

/** The "@word" right before the caret, if the caret is in one: where it starts and what is typed after "@". */
function mentionAt(text: string, caret: number): { start: number; query: string } | null {
  const m = /(^|\s)@(\w*)$/.exec(text.slice(0, caret));
  return m ? { start: caret - m[2].length - 1, query: m[2].toLowerCase() } : null;
}

interface Props {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  agents: AgentConfig[];
  placeholder: string;
  badge: Record<string, string>;
}

/** The chat box: typing "@" lists the project's agents; ↑/↓ move, Enter or Tab picks, Esc closes. */
export function MentionInput({ value, onChange, onSubmit, agents, placeholder, badge }: Props) {
  const ref = useRef<HTMLInputElement>(null);
  const [mention, setMention] = useState<{ start: number; query: string } | null>(null);
  const [active, setActive] = useState(0);

  const choices = useMemo(() => {
    if (!mention) return [];
    const seen = new Set<string>();
    const order = Object.keys(ROLE_TAG);
    return agents
      .filter((a) => ROLE_TAG[a.role] && !seen.has(a.role) && seen.add(a.role))
      .sort((a, b) => order.indexOf(a.role) - order.indexOf(b.role))
      .filter((a) => {
        const { tag, aliases } = ROLE_TAG[a.role];
        const q = mention.query;
        const words = a.display_name.toLowerCase().split(/\s+/);
        return [tag, ...aliases, ...words].some((t) => t.startsWith(q)); // "@d": DEV, not "Code Reviewer"
      });
  }, [agents, mention]);
  const open = choices.length > 0;

  function track(text: string, caret: number | null) {
    const next = caret === null ? null : mentionAt(text, caret);
    setMention(next);
    if (next?.query !== mention?.query) setActive(0);
  }

  function pick(agent: AgentConfig) {
    if (!mention) return;
    const caret = ref.current?.selectionStart ?? value.length;
    const rest = value.slice(caret).replace(/^\w*/, ""); // the caret may sit inside the word
    const insert = `@${ROLE_TAG[agent.role].tag} `;
    const text = value.slice(0, mention.start) + insert + rest.replace(/^ /, "");
    onChange(text);
    setMention(null);
    const at = mention.start + insert.length;
    requestAnimationFrame(() => {
      ref.current?.focus();
      ref.current?.setSelectionRange(at, at);
    });
  }

  function onKeyDown(e: React.KeyboardEvent<HTMLInputElement>) {
    if (open) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        const step = e.key === "ArrowDown" ? 1 : -1;
        setActive((i) => (i + step + choices.length) % choices.length);
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        pick(choices[Math.min(active, choices.length - 1)]);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        setMention(null);
        return;
      }
    }
    if (e.key === "Enter") onSubmit();
  }

  return (
    <div className="relative flex-1">
      {open && (
        <div
          role="listbox"
          aria-label="Agents"
          className="absolute bottom-full left-0 mb-1.5 w-80 max-h-64 overflow-y-auto rounded-lg border border-[var(--border)] bg-[var(--surface)] shadow-lg z-20 py-1"
        >
          <div className="px-2.5 pt-1 pb-1.5 text-[10px] font-bold uppercase tracking-wider text-[var(--text-muted)]">
            Tag an agent · ↑↓ · Enter
          </div>
          {choices.map((a, i) => (
            <button
              key={a.role}
              type="button"
              role="option"
              aria-selected={i === active}
              onMouseDown={(e) => e.preventDefault()} // keep the caret in the input
              onClick={() => pick(a)}
              onMouseEnter={() => setActive(i)}
              className={`w-full flex items-center gap-2 px-2.5 py-1.5 text-left text-xs cursor-pointer ${
                i === active ? "bg-[var(--accent-soft)]" : ""
              }`}
            >
              <span className="font-mono font-semibold w-20 shrink-0">@{ROLE_TAG[a.role].tag}</span>
              <span className={`text-[9px] font-bold px-1.5 py-0.5 rounded-full shrink-0 ${badge[a.role] || ""}`}>{a.role}</span>
              <span className="truncate text-[var(--text-muted)]">{a.display_name}</span>
            </button>
          ))}
        </div>
      )}
      <input
        ref={ref}
        value={value}
        onChange={(e) => {
          onChange(e.target.value);
          track(e.target.value, e.target.selectionStart);
        }}
        onKeyDown={onKeyDown}
        onKeyUp={(e) => {
          if (e.key === "ArrowLeft" || e.key === "ArrowRight" || e.key === "Home" || e.key === "End") {
            track(e.currentTarget.value, e.currentTarget.selectionStart);
          }
        }}
        onClick={(e) => track(e.currentTarget.value, e.currentTarget.selectionStart)}
        onBlur={() => setMention(null)}
        placeholder={placeholder}
        aria-autocomplete="list"
        aria-expanded={open}
        className="w-full rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-xs focus:outline-none focus:border-[var(--accent)]"
      />
    </div>
  );
}
