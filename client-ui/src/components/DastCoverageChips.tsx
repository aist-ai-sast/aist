import { formatCount } from "../lib/dastRun";
import type { DastRunSummary } from "../types";

type Coverage = Pick<DastRunSummary, "coverageUnit" | "analysed" | "reachable" | "beyondPlan">;

export default function DastCoverageChips({ run }: { run: Coverage }) {
  const unit = run.coverageUnit ? `${run.coverageUnit}s` : "units";
  const coverage = run.analysed === null ? null : run.reachable === null
    ? `${formatCount(run.analysed)} ${unit} analysed`
    : `${formatCount(run.analysed)} / ${formatCount(run.reachable)} ${unit} analysed`;

  return (
    <>
      {coverage ? (
        <span className="rounded-full border border-night-500 bg-night-900 px-3 py-1 text-xs text-slate-200">
          {coverage}
        </span>
      ) : null}
      {run.beyondPlan !== null && run.beyondPlan > 0 ? (
        <span className="rounded-full border border-amber-400/35 bg-amber-400/10 px-3 py-1 text-xs text-amber-400">
          {formatCount(run.beyondPlan)} beyond plan
        </span>
      ) : null}
    </>
  );
}
