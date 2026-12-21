"use client";

import { useState } from "react";
import { BookCheck, BookX, Loader2 } from "lucide-react";
import { api, type Member, type MergeRequest } from "@/lib/api";

/** Why a maintainer cannot merge yet because of docs/spec ("" when nothing blocks). */
export function specBlock(mr: MergeRequest): string {
  if (!mr.spec_files?.length || mr.spec_approval_current) return "";
  return mr.spec_approved_by
    ? `Spec changed after ${mr.spec_approved_by}'s approval: the Tech Lead must approve again`
    : "Changes docs/spec: the Tech Lead must approve first";
}

export function SpecBadge({ mr }: { mr: MergeRequest }) {
  if (!mr.spec_files?.length) return null;
  return mr.spec_approval_current ? (
    <span className="inline-flex items-center gap-1 text-[10px] font-bold px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-700 dark:text-emerald-300">
      <BookCheck className="w-3 h-3" /> spec approved
    </span>
  ) : (
    <span className="inline-flex items-center gap-1 text-[10px] font-bold px-1.5 py-0.5 rounded bg-rose-500/10 text-rose-700 dark:text-rose-300">
      <BookX className="w-3 h-3" /> spec: Tech Lead
    </span>
  );
}

/** The Tech Lead's approval of the docs/spec part of an MR, with the approve button for a Tech Lead. */
export function SpecApproval({ projectId, mr, activeMember, onChanged, compact = false }: {
  projectId: string;
  mr: MergeRequest;
  activeMember: Member;
  onChanged: (mr: MergeRequest) => void;
  compact?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (!mr.spec_files?.length || mr.state !== "opened") return null;

  const ok = mr.spec_approval_current;
  const isLead = activeMember.role === "TECH_LEAD";
  const leads = mr.spec_reviewers.join(", ") || "no Tech Lead in this project yet";
  const files = mr.spec_files.map((f) => f.replace(/^docs\/spec\//, ""));

  return (
    <div className={`rounded-lg border px-3 py-2 text-[11px] flex flex-wrap items-center gap-x-3 gap-y-1.5 ${
      ok ? "border-emerald-400/60 bg-emerald-500/5" : "border-rose-400/60 bg-rose-500/5"}`}>
      <span className="flex items-center gap-1.5 font-bold">
        {ok ? <BookCheck className="w-4 h-4 text-emerald-600" /> : <BookX className="w-4 h-4 text-rose-600" />}
        {ok
          ? `Spec approved by ${mr.spec_approved_by} (Tech Lead) at ${mr.spec_approved_sha.slice(0, 7)}`
          : mr.spec_approved_by
            ? `Spec changed after ${mr.spec_approved_by}'s approval (${mr.spec_approved_sha.slice(0, 7)} → ${mr.sha.slice(0, 7)})`
            : "Spec change: waiting for the Tech Lead's approval"}
      </span>
      {!compact && (
        <span className="text-[var(--text-muted)] font-mono truncate max-w-full" title={mr.spec_files.join("\n")}>
          {files.length} file{files.length > 1 ? "s" : ""}: {files.slice(0, 5).join(", ")}{files.length > 5 ? ", …" : ""}
        </span>
      )}
      <span className="ml-auto flex items-center gap-2">
        {!ok && !isLead && <span className="text-[var(--text-muted)]">Approver: {leads}. No merge before.</span>}
        {!ok && isLead && (
          <button
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              setError("");
              try {
                onChanged(await api.approveSpec(projectId, mr.iid, activeMember.id));
              } catch (e) {
                setError(String(e).replace(/^Error: /, ""));
              } finally {
                setBusy(false);
              }
            }}
            className="inline-flex items-center gap-1.5 rounded-md bg-emerald-600 text-white px-2.5 py-1 font-semibold disabled:opacity-50 cursor-pointer"
          >
            {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <BookCheck className="w-3.5 h-3.5" />}
            Approve spec as {activeMember.name}
          </button>
        )}
      </span>
      {error && <span className="w-full text-red-500">{error}</span>}
    </div>
  );
}
