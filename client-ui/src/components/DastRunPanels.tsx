import { useMemo, useState } from "react";

import { usePipelineDastRun } from "../lib/queries";
import { formatCount, formatDuration } from "../lib/dastRun";
import type { DastRunSummary } from "../types";
import PageErrorState from "./PageErrorState";
import DastCoverageChips from "./DastCoverageChips";

const COVERAGE_STAGE_LABELS = {
  discovered: "Discovered",
  reachable: "Reachable",
  analysed: "Analysed",
  planned: "Planned",
} as const;
type CoverageStage = keyof typeof COVERAGE_STAGE_LABELS;

/** A field is rendered only when the report carried it — never as a zero or a dash. */
function Field({ label, value }: { label: string; value: string | null }) {
  if (value === null) return null;
  return (
    <div className="min-w-0">
      <span className="block text-[10px] uppercase tracking-[0.18em] text-slate-500">{label}</span>
      <span className="block break-words text-xs leading-snug text-slate-100">{value}</span>
    </div>
  );
}

function Panel({ title, aside, children }: { title: string; aside?: string | null; children: React.ReactNode }) {
  return (
    <section className="rounded-xl border border-night-500 bg-night-900 px-4 py-3">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-3">
        <span className="text-xs font-semibold text-slate-100">{title}</span>
        {aside ? <span className="text-[11px] text-slate-400">{aside}</span> : null}
      </div>
      {children}
    </section>
  );
}

/**
 * Compact counters for the collapsed pipeline row. Each chip appears only when its own
 * numbers are present, so a report that skipped a block simply has one fewer chip.
 */
export function DastRunChips({ run }: { run: DastRunSummary }) {
  const kind = run.runType ? `DAST · ${run.runType}` : "DAST";
  return (
    <div className="mt-3 flex flex-wrap items-center gap-2">
      <span className="inline-flex items-center gap-2 rounded-full border border-brand-600/35 bg-brand-600/10 px-3 py-1 text-xs text-brand-500">
        <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" />
        {kind}
      </span>
      <DastCoverageChips run={run} />
    </div>
  );
}

/** Below `sm`, the track spans its own row; wider panels align label, track and count. */
function CoverageBar({ stage, value, of, note }: { stage: CoverageStage; value: number; of: number; note: string | null }) {
  const width = of > 0 ? Math.min((value / of) * 100, 100) : 0;
  const isPlan = stage === "planned";
  return (
    <div className="grid grid-cols-[1fr_auto] items-center gap-x-3 gap-y-1 sm:grid-cols-[84px_1fr_auto] sm:gap-y-0">
      <span className="col-start-1 row-start-1 text-[11px] text-slate-300">{COVERAGE_STAGE_LABELS[stage]}</span>
      <div className="col-span-2 row-start-2 h-[22px] overflow-hidden rounded-[5px] bg-night-500/45 sm:col-span-1 sm:col-start-2 sm:row-start-1">
        <div
          className={[
            "h-full rounded-[5px]",
            isPlan ? "border-r-2 border-amber-400 bg-amber-400/25" : "bg-brand-500/70",
          ].join(" ")}
          style={{ width: `${width}%` }}
        />
      </div>
      <span className="col-start-2 row-start-1 text-right text-xs text-slate-100 sm:col-start-3 sm:min-w-[112px]">
        {formatCount(value)}
        {note ? <span className="ml-1 text-[11px] text-slate-400">{note}</span> : null}
      </span>
    </div>
  );
}

/**
 * A report may legitimately carry thousands of names, so only this many go into the DOM at
 * a time and the rest arrive by the button below. The count that matched is always stated,
 * so a trimmed list reads as trimmed rather than as the whole set.
 */
const INVENTORY_PAGE_SIZE = 250;

function EndpointInventory({ names, beyondPlan, unit }: { names: string[]; beyondPlan: Set<string>; unit: string }) {
  const [query, setQuery] = useState("");
  const [beyondOnly, setBeyondOnly] = useState(false);
  const [shownCount, setShownCount] = useState(INVENTORY_PAGE_SIZE);

  const matching = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return names.filter(
      (name) => (!needle || name.toLowerCase().includes(needle)) && (!beyondOnly || beyondPlan.has(name)),
    );
  }, [names, query, beyondOnly, beyondPlan]);

  const visible = matching.slice(0, shownCount);
  const hidden = matching.length - visible.length;

  // A narrower filter starts its own list; keeping a grown count would otherwise dump
  // hundreds of rows the moment the filter is cleared again.
  const narrow = (apply: () => void) => {
    apply();
    setShownCount(INVENTORY_PAGE_SIZE);
  };

  return (
    <Panel
      title={`${unit} analysed (${formatCount(names.length)})`}
      aside={hidden > 0 ? `showing ${visible.length} of ${formatCount(matching.length)}` : `showing ${visible.length}`}
    >
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <input
          type="search"
          value={query}
          onChange={(event) => narrow(() => setQuery(event.target.value))}
          placeholder={`Filter ${unit.toLowerCase()}…`}
          aria-label={`Filter analysed ${unit.toLowerCase()}`}
          className="min-w-[160px] flex-1 rounded-lg border border-night-500 bg-night-800 px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-500"
        />
        {beyondPlan.size > 0 ? (
          <button
            type="button"
            aria-pressed={beyondOnly}
            onClick={() => narrow(() => setBeyondOnly((current) => !current))}
            className={[
              "rounded-lg border px-3 py-1.5 text-[11px] transition",
              beyondOnly
                ? "border-amber-400/50 bg-amber-400/10 text-amber-400"
                : "border-night-500 bg-night-800 text-slate-300 hover:border-brand-500/45 hover:text-slate-100",
            ].join(" ")}
          >
            Beyond plan only ({beyondPlan.size})
          </button>
        ) : null}
      </div>
      {/* The height clamp is a desktop convenience: on a phone it becomes a scroll box
          nested inside the page scroll, so there the list simply grows by the button. */}
      <div className="aist-scrollbar flex flex-wrap content-start gap-1.5 sm:max-h-44 sm:overflow-y-auto sm:pr-1">
        {visible.length === 0 ? (
          <span className="py-1 text-[11px] text-slate-500">No {unit.toLowerCase()} matches that filter.</span>
        ) : (
          visible.map((name) => {
            const beyond = beyondPlan.has(name);
            return (
              <span
                key={name}
                title={beyond ? "Analysed beyond the run plan" : undefined}
                className={[
                  "inline-flex max-w-full items-center gap-1.5 break-all rounded-full border px-2.5 py-0.5 font-mono text-[11px]",
                  beyond ? "border-amber-400/40 text-amber-200/90" : "border-night-500 bg-night-800/75 text-slate-300",
                ].join(" ")}
              >
                {beyond ? <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-amber-400" aria-hidden="true" /> : null}
                {name}
              </span>
            );
          })
        )}
      </div>
      {hidden > 0 ? (
        <button
          type="button"
          onClick={() => setShownCount((current) => current + INVENTORY_PAGE_SIZE)}
          className="mt-3 w-full rounded-lg border border-night-500 bg-night-800 px-3 py-1.5 text-[11px] text-slate-300 transition hover:border-brand-500/45 hover:text-slate-100"
        >
          Show {Math.min(hidden, INVENTORY_PAGE_SIZE)} more of {formatCount(matching.length)}
        </button>
      ) : null}
    </Panel>
  );
}

/**
 * Coverage of the report accepted onto this pipeline. Gated on the presence of
 * the metadata rather than on the execution type, so an operator upload — which is a
 * MANUAL_IMPORT pipeline and carries no DAST outcome — still shows its run.
 */
export default function DastRunPanels({ pipelineId }: { pipelineId: string }) {
  const dastRunQuery = usePipelineDastRun(pipelineId);
  const run = dastRunQuery.data;

  if (dastRunQuery.isLoading) {
    return <div className="rounded-xl border border-night-500 bg-night-900 px-4 py-3 text-xs text-slate-400">Loading run metadata…</div>;
  }
  if (dastRunQuery.isError) {
    return (
      <div role="alert">
        <PageErrorState error={dastRunQuery.error} fallbackTitle="Could not load run coverage" />
        <button type="button" className="text-xs text-brand-500" onClick={() => void dastRunQuery.refetch()}>
          Retry loading coverage
        </button>
      </div>
    );
  }
  if (!run) return null;

  const unitLabel = run.coverageUnit ? `${run.coverageUnit.charAt(0).toUpperCase()}${run.coverageUnit.slice(1)}s` : "Targets";
  const coverageStages: Array<{ id: CoverageStage; value: number | null }> = [
    { id: "discovered", value: run.discovered },
    { id: "reachable", value: run.reachable },
    { id: "analysed", value: run.analysed },
    { id: "planned", value: run.planned },
  ];
  const presentStages = coverageStages.filter((stage) => stage.value !== null);
  const scale = Math.max(...presentStages.map((stage) => stage.value ?? 0), 1);

  return (
    <div className="flex flex-col gap-3.5">
      <Panel title="Run">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <Field label="Run ID" value={run.runId} />
          <Field label="Stand" value={run.standId} />
          <Field label="Target" value={run.targetId} />
          <Field label="Entry host" value={run.targetHost} />
          <Field label="Family" value={run.productFamily} />
          <Field label="Tier" value={run.tier} />
          <Field label="Run type" value={run.runType} />
          <Field label="Duration" value={formatDuration(run.durationSeconds)} />
        </div>
      </Panel>

      {presentStages.length > 0 ? (
        <Panel title="Scan coverage" aside={run.coverageUnit ? `unit: ${run.coverageUnit}` : null}>
          <div className="flex flex-col gap-2.5">
            {presentStages.map((stage) => (
              <CoverageBar
                key={stage.id}
                stage={stage.id}
                value={stage.value as number}
                of={scale}
                note={
                  stage.id === "reachable" && run.discovered
                    ? `${Math.round(((stage.value as number) / run.discovered) * 100)}% of discovered`
                    : stage.id === "analysed" && run.reachable
                      ? `${Math.round(((stage.value as number) / run.reachable) * 100)}% of reachable`
                      : stage.id === "planned"
                        ? "plan for this run"
                        : null
                }
              />
            ))}
          </div>
          {run.beyondPlan !== null && run.beyondPlan > 0 ? (
            <div className="mt-3.5 flex flex-wrap items-center gap-2 border-t border-night-500/70 pt-3 text-[11px] text-slate-300">
              <span className="inline-flex items-center gap-2 rounded-full border border-amber-400/35 bg-amber-400/10 px-3 py-1 text-amber-400">
                <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" />
                {formatCount(run.beyondPlan)} analysed beyond plan
              </span>
              <span>The run went past its own plan.</span>
            </div>
          ) : null}
        </Panel>
      ) : null}

      {run.analysedNames ? (
        <EndpointInventory
          names={run.analysedNames}
          beyondPlan={new Set(run.beyondPlanNames ?? [])}
          unit={unitLabel}
        />
      ) : null}
    </div>
  );
}
