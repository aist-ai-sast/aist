import type { ProjectAction } from "../types";
import { Suspense, lazy } from "react";
import type { AIResponse, Finding } from "../types";
import type { TagFilterValue } from "../lib/tagFilter";
import { type FindingCloseReason, useExportFinding } from "../lib/mutations";
import { useToast } from "./ToastProvider";
import FindingStatusActions from "./FindingStatusActions";
import FindingSeverityControl from "./FindingSeverityControl";
import RetestButton from "./retest/RetestButton";
import { Link } from "react-router-dom";
import { getRoute } from "../lib/routes";

const FindingDetailTabs = lazy(() => import("./FindingDetailTabs"));

type DetailPanelProps = {
  finding?: Finding;
  projectActions?: ProjectAction[];
  aiResponse?: AIResponse | null;
  embedded?: boolean;
  tagFilter?: TagFilterValue;
  onTagFilterChange?: (value: TagFilterValue) => void;
  selectedCwe?: string;
  onToggleCwe?: (cwe: string) => void;
  onCloseApplied?: (findingId: number, reason: FindingCloseReason | "risk_accepted") => void;
  onReopened?: (findingId: number) => void;
  onSeverityChanged?: (findingId: number, severity: "Critical" | "High" | "Medium" | "Low" | "Info") => void;
  isStatusEditLocked?: boolean;
  /** Present only for a platform administrator on an open finding. */
  onRetest?: () => void;
};

export default function DetailPanel({
  finding,
  projectActions,
  aiResponse,
  embedded = false,
  tagFilter,
  onTagFilterChange,
  selectedCwe,
  onToggleCwe,
  onCloseApplied,
  onReopened,
  onSeverityChanged,
  isStatusEditLocked = false,
  onRetest,
}: DetailPanelProps) {
  const exportFinding = useExportFinding();
  const toast = useToast();
  if (!finding) {
    if (embedded) return null;
    return (
      <aside className="p-5 text-sm text-slate-400 aist-card">
        Select a finding to view detail.
      </aside>
    );
  }

  const exportDisabled = !finding?.id;
  const headerAction = (
    <div className="flex items-center gap-2">
    {onRetest ? <RetestButton finding={finding} onRetest={onRetest} /> : null}
    <button
      className="aist-icon-button h-10 disabled:opacity-50"
      onClick={() => {
        if (!finding?.id) {
          toast.push("Finding export is unavailable.", "error");
          return;
        }
        exportFinding.mutate(
          { findingId: finding.id },
          {
            onSuccess: () => {
              toast.push("Export started.", "success");
            },
            onError: (error) => {
              const message = error instanceof Error ? error.message : String(error);
              toast.push(`Export failed: ${message}`, "error");
            },
          },
        );
      }}
      disabled={exportDisabled}
      title="Export finding"
    >
      <svg viewBox="0 0 24 24" className="h-3.5 w-3.5" aria-hidden="true">
        <path
          fill="currentColor"
          d="M12 3l4 4h-3v6h-2V7H8l4-4Zm-7 12h14v4a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-4Zm3 2v2h8v-2H8Z"
        />
      </svg>
      Export
    </button>
    </div>
  );

  const content = (
    <>
      {embedded ? null : (
        <>
          <div className="flex items-center justify-between gap-3">
            <div className="text-xs uppercase tracking-[0.2em] text-slate-400">
              Finding Detail
            </div>
            {headerAction}
          </div>
          <h2 className="mt-3 text-lg font-semibold text-white line-clamp-2" title={finding.title}>
            {finding.title}
          </h2>
        </>
      )}
      {embedded ? (
        <div className="flex items-center justify-between gap-3">
          <div className="text-xs uppercase tracking-[0.2em] text-slate-400">Detail</div>
          {headerAction}
        </div>
      ) : null}
      <div className="mt-3" />
      <div className="mt-4">
        <Suspense
          fallback={(
            <div className="rounded-xl border border-night-500 bg-night-900 px-4 py-3 text-sm text-slate-400">
              Loading detail...
            </div>
          )}
        >
          <FindingDetailTabs
            finding={finding}
            projectActions={projectActions}
            aiResponse={aiResponse}
            embedded={embedded}
            tagFilter={tagFilter}
            onTagFilterChange={onTagFilterChange}
            selectedCwe={selectedCwe}
            onToggleCwe={onToggleCwe}
          />
        </Suspense>
      </div>
      <div className="mt-4 flex flex-wrap items-end gap-3">
        <FindingSeverityControl
          finding={finding}
          projectActions={projectActions}
          onChanged={(severity) => onSeverityChanged?.(finding.id, severity)}
          isLocked={isStatusEditLocked}
        />
        <FindingStatusActions
          finding={finding}
          projectActions={projectActions}
          onApplied={(reason) => onCloseApplied?.(finding.id, reason)}
          onReopened={() => onReopened?.(finding.id)}
          isLocked={isStatusEditLocked}
        />
      </div>
      <Link
        to={getRoute("ui_finding_detail_path", { id: finding.id })}
        className="mt-4 inline-flex text-sm text-brand-500"
      >
        Open full detail →
      </Link>
    </>
  );

  if (embedded) {
    return <div className="space-y-4">{content}</div>;
  }

  return <aside className="p-5 aist-card">{content}</aside>;
}
