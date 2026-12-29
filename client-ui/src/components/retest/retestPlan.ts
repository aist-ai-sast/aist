import { SEVERITY_ORDER } from "../../lib/badgeStyles";
import type { RetestChoice, RetestEnvironment, RetestPlace, RetestPreview, RetestRow } from "../../lib/retestPreview";

export type OwnChoice = { address?: string; note?: string };

/** What the requester changed: an address for all findings of one service, or for one finding. */
export type RetestEdits = {
  environment?: RetestEnvironment;
  note: string;
  byService: Record<string, string>;
  byFinding: Record<string, OwnChoice>;
};
export const NO_EDITS: RetestEdits = { note: "", byService: {}, byFinding: {} };

export type RetestLine = {
  key: string;
  row: RetestRow;
  address: string;
  options: string[];
  own?: OwnChoice;
  refusal: string;
};
export type RetestGroup = { key: string; foundAt: string; address: string; options: string[]; lines: RetestLine[] };

const isAt = (one: RetestPlace, other: RetestPlace) => one.tier === other.tier && one.stand === other.stand;

/** The environment to begin with: the one DAST settled on, or the one most of the findings were found in. */
export function firstEnvironment(preview: RetestPreview): RetestEnvironment | undefined {
  const { environments, rows } = preview;
  if (!environments) return undefined;
  const settled = environments.find((item) => isAt(item, preview));
  if (settled) return settled;
  const found = (item: RetestEnvironment) =>
    rows.filter((row) => row.places.some((place) => isAt(place, item) && place.address === row.address)).length;
  return [...environments].sort((a, b) => found(b) - found(a))[0];
}

/** The findings by the service they were found on, each with the address it would be checked at. */
export function planOf(preview: RetestPreview, edits: RetestEdits): RetestGroup[] {
  const { environment } = edits;
  const began = firstEnvironment(preview);
  const optionsOf = (row: RetestRow) =>
    environment ? row.places.filter((place) => isAt(place, environment)).map((place) => place.address) : [];
  const inFirst = !environment || !began || isAt(environment, began);
  /** Where it was found, unless that address belongs to another environment than the one chosen. */
  const suggested = (row: RetestRow) => {
    const options = optionsOf(row);
    const elsewhere = !options.includes(row.address) && row.places.some((place) => place.address === row.address);
    return inFirst && !elsewhere ? row.address : (options[0] ?? (inFirst ? row.address : ""));
  };

  const groups = new Map<string, RetestGroup>();
  for (const row of preview.rows) {
    let group = groups.get(row.found_at);
    if (!group) {
      const address = edits.byService[row.found_at] ?? suggested(row);
      group = { key: `service:${row.found_at}`, foundAt: row.found_at, address, options: optionsOf(row), lines: [] };
      groups.set(row.found_at, group);
    }
    const key = `${row.finding}@${row.found_at}`;
    const own = edits.byFinding[key];
    const address = own?.address ?? (preview.environments ? group.address : row.address);
    group.lines.push({
      key, row, address, own, options: optionsOf(row), refusal: address === row.address ? row.refusal : "",
    });
  }
  const rank = (line: RetestLine) => SEVERITY_ORDER.indexOf(line.row.severity);
  groups.forEach((group) => group.lines.sort((a, b) => rank(a) - rank(b)));
  return [...groups.values()].sort(
    (a, b) => Number(!!a.foundAt) - Number(!!b.foundAt) || b.lines.length - a.lines.length,
  );
}

export function choicesOf(preview: RetestPreview, lines: RetestLine[], note: string): RetestChoice[] {
  return lines.map(({ row, address, own }) => ({
    finding: row.finding,
    note: own?.note || note,
    ...(preview.environments ? { found_at: row.found_at, address } : {}),
  }));
}
