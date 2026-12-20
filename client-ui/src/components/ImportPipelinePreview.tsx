import { severityBadgeClass } from "../lib/badgeStyles";
import { formatCount, normalizeDastRunSummary } from "../lib/dastRun";
import type { ImportPipelinePreview as Preview } from "../lib/mutations";
import type { Severity } from "../types";
import DastCoverageChips from "./DastCoverageChips";

export default function ImportPipelinePreview({ preview, requiresSourceRepository }: {
  preview: Preview;
  requiresSourceRepository: boolean;
}) {
  const coverage = normalizeDastRunSummary(preview.dast_run);
  return (
    <>
      <div className="grid grid-cols-2 gap-3 text-xs">
        <div>
          <span className="text-slate-400">Report</span>
          <p className="text-slate-100">{preview.name || "—"} {preview.version || ""}</p>
        </div>
        <div>
          <span className="text-slate-400">Findings</span>
          <p className="text-slate-100">{preview.findings_count}</p>
        </div>
      </div>
      {preview.sections?.some((section) => section.repository !== null) ? (
        <div className="rounded-xl border border-slate-700/60 bg-slate-900/40 p-3 text-xs">
          <p className="mb-2 font-medium text-slate-200">Import destinations</p>
          <ul className="space-y-3">
            {preview.sections.map((section) => (
              <li key={section.repository ?? "default"} className="space-y-1">
                <p className="text-slate-100">{section.repository ?? "Report"} → {section.project_name}</p>
                <p className="break-all text-slate-400">
                  {formatCount(section.findings_count)} findings · {section.actual_source_commit ?? "Target version"}
                </p>
                {section.fallback_reason ? (
                  <p className="text-amber-300">
                    Kept in the selected project: {section.fallback_reason === "missing_source_commit"
                      ? "no source commit was reported."
                      : section.fallback_reason === "ambiguous_binding"
                        ? "more than one enabled binding matches this repository."
                        : "no enabled binding matches this repository."}
                  </p>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {coverage ? <div className="flex flex-wrap items-center gap-2"><DastCoverageChips run={coverage} /></div> : null}
      <div className="flex flex-wrap gap-2">
        {(Object.entries(preview.severity_breakdown) as [Severity, number][]).map(([severity, count]) => (
          <span key={severity} className={`rounded-full border px-2 py-0.5 text-[11px] ${severityBadgeClass(severity)}`}>
            {severity}: {count}
          </span>
        ))}
      </div>
      {requiresSourceRepository ? (
        <div className="flex flex-col gap-1 text-xs text-slate-400">
          <span>Actual source commit</span>
          <code className="break-all rounded-lg border border-night-500 bg-night-800 px-3 py-2 text-sm text-slate-100">
            {preview.actual_source_commit || "—"}
          </code>
          <span className="text-[11px] text-slate-500">
            Verified from the signed DAST result for the selected binding; it cannot be overridden.
          </span>
        </div>
      ) : (
        <p className="text-[11px] text-slate-500">
          This target has no source repository requirement; the pipeline will not be linked to a project version.
        </p>
      )}
    </>
  );
}
