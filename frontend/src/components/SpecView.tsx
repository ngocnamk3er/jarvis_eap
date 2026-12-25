"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { Code2, ExternalLink, FileText, GitBranch, Loader2, Network, RefreshCw } from "lucide-react";
import { api, type Member, type MergeRequest, type Project, type SpecTree } from "@/lib/api";
import { SpecApproval } from "@/components/SpecApproval";

/** Self-hosted draw.io (docker drawio-web, infra/drawio): the viewer script and the editor come from here, never from diagrams.net. */
const DRAWIO_URL = process.env.NEXT_PUBLIC_DRAWIO_URL || "http://127.0.0.1:8095";
const README = "README.md";

/** Heading ids as GitHub makes them, so links such as refunds.md#r-ref-4 work here and on the code host alike. */
function slug(text: string) {
  return text.toLowerCase().trim().replace(/[^\p{L}\p{N}\s_-]/gu, "").replace(/\s/g, "-");
}
const anchorId = (s: string) => `spec-${s}`;

function textOf(children: ReactNode): string {
  if (children == null || typeof children === "boolean") return "";
  if (typeof children === "string" || typeof children === "number") return String(children);
  if (Array.isArray(children)) return children.map(textOf).join("");
  if (typeof children === "object" && "props" in children) {
    return textOf((children.props as { children?: ReactNode }).children);
  }
  return "";
}

/** Resolve a link relative to the file it appears in; returns a repository path. */
function resolvePath(from: string, href: string): string {
  const parts = from.split("/").slice(0, -1);
  for (const p of href.split("/")) {
    if (p === "..") parts.pop();
    else if (p && p !== ".") parts.push(p);
  }
  return parts.join("/");
}

/* ---------- Mermaid ---------- */

let mermaidSeq = 0;

function MermaidBlock({ code }: { code: string }) {
  const [svg, setSvg] = useState("");
  const [err, setErr] = useState("");
  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const mermaid = (await import("mermaid")).default;
        mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: "default" });
        await mermaid.parse(code); // throws on a syntax error without drawing an error box into the page
        const out = await mermaid.render(`spec-mermaid-${++mermaidSeq}`, code);
        if (live) { setSvg(out.svg); setErr(""); }
      } catch (e) {
        if (live) { setSvg(""); setErr(e instanceof Error ? e.message : String(e)); }
      }
    })();
    return () => { live = false; };
  }, [code]);

  if (err) {
    return (
      <div className="my-3 rounded-lg border border-red-400/60 bg-red-500/5 p-3 text-xs">
        <div className="font-bold text-red-500 mb-1">Mermaid diagram does not parse</div>
        <pre className="whitespace-pre-wrap text-[11px] text-[var(--text-muted)]">{err}</pre>
        <pre className="mt-2 whitespace-pre-wrap text-[11px]">{code}</pre>
      </div>
    );
  }
  if (!svg) return <div className="my-3 text-xs text-[var(--text-muted)]">Rendering diagram…</div>;
  return (
    <div className="my-3 rounded-lg border border-[var(--border)] bg-white p-3 overflow-x-auto flex justify-center"
         // mermaid sanitises labels itself in "strict" security level
         dangerouslySetInnerHTML={{ __html: svg }} />
  );
}

/* ---------- draw.io ---------- */

let viewerLoad: Promise<void> | null = null;

function loadViewer(): Promise<void> {
  if (viewerLoad) return viewerLoad;
  const w = window as unknown as Record<string, unknown>;
  w.DRAWIO_BASE_URL = DRAWIO_URL;
  w.DRAWIO_VIEWER_URL = `${DRAWIO_URL}/js/viewer-static.min.js`;
  w.DRAWIO_LIGHTBOX_URL = DRAWIO_URL;
  viewerLoad = new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = `${DRAWIO_URL}/js/viewer-static.min.js`;
    s.onload = () => resolve();
    s.onerror = () => {
      viewerLoad = null;
      reject(new Error(`The draw.io viewer did not load from ${DRAWIO_URL}. Is the drawio-web container running (infra/drawio)?`));
    };
    document.head.appendChild(s);
  });
  return viewerLoad;
}

/** draw.io "#R" link: base64(deflate-raw(encodeURIComponent(xml))), opened in the self-hosted editor. */
async function editorUrl(xml: string): Promise<string> {
  const stream = new Blob([new TextEncoder().encode(encodeURIComponent(xml))])
    .stream()
    .pipeThrough(new CompressionStream("deflate-raw"));
  const bytes = new Uint8Array(await new Response(stream).arrayBuffer());
  let bin = "";
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return `${DRAWIO_URL}/#R${encodeURIComponent(btoa(bin))}`;
}

function DrawioBlock({ xml, name }: { xml: string; name: string }) {
  const box = useRef<HTMLDivElement>(null);
  const [err, setErr] = useState("");
  const [editHref, setEditHref] = useState("");

  useEffect(() => {
    let live = true;
    editorUrl(xml).then((u) => live && setEditHref(u)).catch(() => undefined);
    loadViewer()
      .then(() => {
        if (!live || !box.current) return;
        box.current.innerHTML = "";
        const div = document.createElement("div");
        div.className = "mxgraph";
        div.setAttribute("data-mxgraph", JSON.stringify({
          xml, toolbar: "zoom layers lightbox", nav: true, resize: true, highlight: "#2563eb", "toolbar-nohide": true,
        }));
        box.current.appendChild(div);
        (window as unknown as { GraphViewer: { processElements: () => void } }).GraphViewer.processElements();
        setErr("");
      })
      .catch((e) => live && setErr(e instanceof Error ? e.message : String(e)));
    return () => { live = false; };
  }, [xml]);

  return (
    <div className="my-3 rounded-lg border border-[var(--border)] bg-white">
      <div className="flex items-center justify-between gap-2 px-3 py-1.5 border-b border-[var(--border)] text-[11px] text-slate-600">
        <span className="flex items-center gap-1.5 font-semibold"><Network className="w-3.5 h-3.5" />{name}</span>
        {editHref && (
          <a href={editHref} target="_blank" rel="noreferrer" className="flex items-center gap-1 hover:text-blue-600"
             title="Opens a copy in the self-hosted draw.io. Changes there are not saved to the repository.">
            Open a copy in draw.io <ExternalLink className="w-3 h-3" />
          </a>
        )}
      </div>
      {err ? <div className="p-3 text-xs text-red-500">{err}</div> : <div ref={box} className="p-2 overflow-auto" />}
    </div>
  );
}

/** A .drawio file referenced from Markdown as an image: ![Deployment](diagrams/deployment.drawio). */
function DrawioFile({ projectId, path, specRef }: { projectId: string; path: string; specRef: string }) {
  const [xml, setXml] = useState("");
  const [err, setErr] = useState("");
  useEffect(() => {
    api.getSpecFile(projectId, path, specRef).then((f) => setXml(f.content)).catch((e) => setErr(String(e)));
  }, [projectId, path, specRef]);
  if (err) return <div className="text-xs text-red-500">{path}: {err}</div>;
  if (!xml) return <div className="text-xs text-[var(--text-muted)]">Loading {path}…</div>;
  return <DrawioBlock xml={xml} name={path.split("/").pop() || path} />;
}

/* ---------- the view ---------- */

export function SpecView({ project, activeMember }: { project: Project; activeMember: Member }) {
  const [mr, setMr] = useState<MergeRequest | null>(null);
  const [tree, setTree] = useState<SpecTree | null>(null);
  const [specRef, setSpecRef] = useState("");
  const [path, setPath] = useState("");
  const [anchor, setAnchor] = useState("");
  const [content, setContent] = useState("");
  const [source, setSource] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const main = useRef<HTMLDivElement>(null);

  const loadTree = useCallback(async (ref: string) => {
    try {
      const t = await api.getSpec(project.id, ref);
      setTree(t);
      setError("");
      setPath((cur) => {
        if (cur && t.files.includes(cur)) return cur;
        const readme = `${t.dir}/${README}`;
        return t.files.includes(readme) ? readme : t.files[0] || "";
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [project.id]);

  useEffect(() => { loadTree(specRef); }, [loadTree, specRef]);

  // On an MR branch, show whether the Tech Lead has approved this spec change.
  const mrIid = tree?.refs.find((r) => r.name === (specRef || tree?.ref))?.iid ?? null;
  useEffect(() => {
    setMr(null);
    if (mrIid == null) return;
    api.getMr(project.id, mrIid).then(setMr).catch(() => setMr(null));
  }, [project.id, mrIid]);

  useEffect(() => {
    if (!path) { setContent(""); return; }
    let live = true;
    setLoading(true);
    api.getSpecFile(project.id, path, specRef)
      .then((f) => live && setContent(f.content))
      .catch((e) => live && setError(e instanceof Error ? e.message : String(e)))
      .finally(() => live && setLoading(false));
    return () => { live = false; };
  }, [project.id, path, specRef]);

  // After a file renders, go to the heading a link pointed at, or to the top.
  useEffect(() => {
    if (loading || !content) return;
    const t = setTimeout(() => {
      const el = anchor ? document.getElementById(anchorId(anchor)) : null;
      if (el) el.scrollIntoView({ block: "start" });
      else main.current?.scrollTo({ top: 0 });
    }, 50);
    return () => clearTimeout(t);
  }, [content, anchor, loading]);

  const open = useCallback((p: string, a = "") => { setPath(p); setAnchor(a); setSource(false); }, []);

  const isDrawio = path.endsWith(".drawio");
  const isMarkdown = path.endsWith(".md");

  const outline = useMemo(() => {
    if (!isMarkdown) return [];
    const out: { level: number; text: string }[] = [];
    let fenced = false;
    for (const line of content.split("\n")) {
      if (line.startsWith("```")) fenced = !fenced;
      const m = !fenced && /^(#{2,3})\s+(.+?)\s*$/.exec(line);
      if (m) out.push({ level: m[1].length, text: m[2] });
    }
    return out;
  }, [content, isMarkdown]);

  const components: Components = useMemo(() => {
    const heading = (Tag: "h1" | "h2" | "h3" | "h4") =>
      function Heading({ children }: { children?: ReactNode }) {
        const id = slug(textOf(children));
        return (
          <Tag id={anchorId(id)} className="group scroll-mt-4">
            {children}
            <a href={`#${id}`} onClick={(e) => { e.preventDefault(); setAnchor(id); }}
               className="ml-2 opacity-0 group-hover:opacity-60 text-[var(--text-muted)] no-underline">#</a>
          </Tag>
        );
      };
    return {
      h1: heading("h1"), h2: heading("h2"), h3: heading("h3"), h4: heading("h4"),
      a({ href = "", children }) {
        if (/^[a-z]+:/i.test(href)) {
          return <a href={href} target="_blank" rel="noreferrer">{children}</a>;
        }
        const [file, hash = ""] = href.split("#");
        const target = file ? resolvePath(path, file) : path;
        return (
          <a href={href} onClick={(e) => {
            e.preventDefault();
            if (target === path) setAnchor(hash);
            else open(target, hash);
          }}>{children}</a>
        );
      },
      img({ src = "", alt = "" }) {
        const s = typeof src === "string" ? src : "";
        if (s.endsWith(".drawio") && !/^[a-z]+:/i.test(s)) {
          return <DrawioFile projectId={project.id} path={resolvePath(path, s)} specRef={specRef} />;
        }
        return <span className="italic text-[var(--text-muted)]">[image: {alt || s}]</span>;
      },
      pre({ node, children }) {
        const code = node?.children?.[0];
        if (code && code.type === "element" && code.tagName === "code") {
          const cls = code.properties?.className;
          const langs = Array.isArray(cls) ? cls.map(String) : [];
          if (langs.includes("language-mermaid")) {
            const text = code.children.map((c) => (c.type === "text" ? c.value : "")).join("");
            return <MermaidBlock code={text.trimEnd()} />;
          }
        }
        return <pre>{children}</pre>;
      },
    };
  }, [path, specRef, project.id, open]);

  const files = tree?.files || [];
  const dir = tree?.dir || "docs/spec";
  const rel = (f: string) => f.slice(dir.length + 1);

  return (
    <div className="h-full flex overflow-hidden">
      {/* Left: version, files, outline */}
      <aside className="w-64 shrink-0 border-r border-[var(--border)] bg-[var(--surface)] flex flex-col overflow-hidden">
        <div className="p-3 border-b border-[var(--border)] space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-[10px] font-bold uppercase tracking-wider text-[var(--text-muted)]">Version</span>
            <button onClick={() => loadTree(specRef)} title="Reload"
                    className="text-[var(--text-muted)] hover:text-[var(--accent)] cursor-pointer">
              <RefreshCw className="w-3.5 h-3.5" />
            </button>
          </div>
          <div className="flex items-center gap-1.5">
            <GitBranch className="w-3.5 h-3.5 text-[var(--text-muted)] shrink-0" />
            <select value={specRef || tree?.ref || ""} onChange={(e) => setSpecRef(e.target.value)}
                    className="w-full rounded-md border border-[var(--border)] bg-[var(--bg)] px-2 py-1 text-xs font-semibold">
              {(tree?.refs || []).map((r) => <option key={r.name} value={r.name}>{r.label}</option>)}
            </select>
          </div>
          <p className="text-[10px] leading-snug text-[var(--text-muted)]">
            Main is the agreed spec. An open merge request shows the spec as it would be after merge.
          </p>
        </div>

        <div className="p-2 overflow-y-auto flex-1">
          <div className="px-2 pb-1 text-[10px] font-bold uppercase tracking-wider text-[var(--text-muted)]">{dir}/</div>
          {files.map((f) => (
            <button key={f} onClick={() => open(f)}
                    className={`w-full flex items-center gap-2 px-2 py-1.5 rounded-md text-xs text-left cursor-pointer ${
                      f === path ? "bg-[var(--accent-soft)] text-[var(--accent)] font-semibold"
                        : "text-[var(--text)] hover:bg-[var(--surface-subtle)]"}`}>
              {f.endsWith(".drawio") ? <Network className="w-3.5 h-3.5 shrink-0" /> : <FileText className="w-3.5 h-3.5 shrink-0" />}
              <span className="truncate font-mono text-[11px]">{rel(f)}</span>
            </button>
          ))}
          {tree && !files.length && (
            <p className="px-2 text-xs text-[var(--text-muted)]">
              No spec at this version yet.{" "}
              {(tree?.refs.length || 0) > 1
                ? "Pick an open merge request under Version to read a spec waiting for approval."
                : `Ask the BA agent to write one under ${dir}/.`}
            </p>
          )}

          {outline.length > 0 && (
            <>
              <div className="px-2 pt-4 pb-1 text-[10px] font-bold uppercase tracking-wider text-[var(--text-muted)]">On this page</div>
              {outline.map((h, i) => (
                <button key={i} onClick={() => setAnchor(slug(h.text))}
                        className={`w-full text-left truncate rounded px-2 py-1 text-[11px] hover:bg-[var(--surface-subtle)] cursor-pointer ${
                          h.level === 3 ? "pl-5 font-mono" : "font-semibold"}`}>
                  {h.text}
                </button>
              ))}
            </>
          )}
        </div>
      </aside>

      {/* Right: the file */}
      <section className="flex-1 flex flex-col overflow-hidden">
        <div className="h-11 shrink-0 border-b border-[var(--border)] bg-[var(--surface)] px-4 flex items-center justify-between gap-3">
          <div className="text-xs font-mono truncate">
            {path || "—"} <span className="text-[var(--text-muted)]">@ {tree?.ref || specRef || "main"}</span>
          </div>
          {path && (
            <button onClick={() => setSource((s) => !s)}
                    className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-[11px] font-semibold cursor-pointer ${
                      source ? "border-[var(--accent)] text-[var(--accent)]" : "border-[var(--border)] text-[var(--text-muted)]"}`}>
              <Code2 className="w-3.5 h-3.5" /> Source
            </button>
          )}
        </div>
        {mr && (
          <div className="shrink-0 border-b border-[var(--border)] bg-[var(--surface)] px-4 py-2">
            <SpecApproval projectId={project.id} mr={mr} activeMember={activeMember} onChanged={setMr} />
          </div>
        )}
        <div ref={main} className="flex-1 overflow-y-auto">
          {error && <div className="m-4 rounded-lg border border-red-400/60 bg-red-500/5 p-3 text-xs text-red-500">{error}</div>}
          {loading && !content ? (
            <div className="p-6 text-xs text-[var(--text-muted)] flex items-center gap-2"><Loader2 className="w-4 h-4 animate-spin" />Loading…</div>
          ) : source ? (
            <pre className="p-4 text-[11px] leading-relaxed whitespace-pre-wrap font-mono">{content}</pre>
          ) : isDrawio ? (
            <div className="p-4"><DrawioBlock xml={content} name={rel(path)} /></div>
          ) : isMarkdown ? (
            <article className="spec-md max-w-4xl px-8 py-6">
              <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>{content}</ReactMarkdown>
            </article>
          ) : (
            <pre className="p-4 text-[11px] whitespace-pre-wrap font-mono">{content}</pre>
          )}
        </div>
      </section>
    </div>
  );
}
