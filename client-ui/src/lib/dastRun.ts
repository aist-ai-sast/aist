/**
 * Shared response normalization and display formatting for DAST run metadata.
 *
 * Formatting helpers return null for absent counters, so callers omit them instead of
 * inventing a zero or a dash. List responses and import previews use the same normalization.
 */

import type { DastRunSummary } from "../types";

export type DastRunSummaryApi = {
  run_id: string;
  run_type: string | null;
  coverage_unit: string | null;
  discovered: number | null;
  reachable: number | null;
  analysed: number | null;
  planned: number | null;
  beyond_plan: number | null;
};

export function normalizeDastRunSummary(api?: DastRunSummaryApi | null): DastRunSummary | null {
  if (!api) return null;
  return {
    runId: api.run_id,
    runType: api.run_type,
    coverageUnit: api.coverage_unit,
    discovered: api.discovered,
    reachable: api.reachable,
    analysed: api.analysed,
    planned: api.planned,
    beyondPlan: api.beyond_plan,
  };
}

const NUMBER = new Intl.NumberFormat("en-US");

export function formatCount(value: number | null | undefined): string | null {
  return value === null || value === undefined ? null : NUMBER.format(value);
}

/** Token counts run to tens of millions, so the headline is compact and the detail exact. */
export function formatCompactTokens(value: number | null | undefined): string | null {
  if (value === null || value === undefined) return null;
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `${Math.round(value / 1_000)}k`;
  return NUMBER.format(value);
}

export function formatDuration(seconds: number | null | undefined): string | null {
  if (seconds === null || seconds === undefined) return null;
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const rest = seconds % 60;
  const parts = [];
  if (hours) parts.push(`${hours}h`);
  if (hours || minutes) parts.push(`${minutes}m`);
  parts.push(`${rest}s`);
  return parts.join(" ");
}
