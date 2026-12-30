import { SEVERITY_ORDER } from "../../lib/badgeStyles";
import type { RetestChoice, RetestEnvironment, RetestRow } from "../../lib/retestPreview";

/** What the requester said about one finding only. */
export type OwnChoice = { addresses?: string[]; note?: string };

export type RetestEdits = {
  /** Absent leaves the choice to DAST. */
  environment?: RetestEnvironment;
  /** Said of every finding. */
  note: string;
  byFinding: Record<number, OwnChoice>;
};
export const NO_EDITS: RetestEdits = { note: "", byFinding: {} };

export const bySeverity = (rows: RetestRow[]): RetestRow[] =>
  [...rows].sort((a, b) => SEVERITY_ORDER.indexOf(a.severity) - SEVERITY_ORDER.indexOf(b.severity));

/** The note said of every finding also holds for one that has its own. */
export const choicesOf = (rows: RetestRow[], { note, byFinding }: RetestEdits): RetestChoice[] =>
  rows.map(({ finding }) => {
    const own = byFinding[finding];
    return {
      finding,
      note: [note, own?.note].filter((text) => text?.trim()).join("\n"),
      ...(own?.addresses?.length ? { addresses: own.addresses } : {}),
    };
  });
