import { useState } from "react";

import { fetchJson } from "./api";
import { newRequestId } from "./requestId";
import type { Severity } from "../types";
import type { TaskStatus } from "./useTaskStatus";
import { useTaskOutcome } from "./useTaskOutcome";

/** What the requester chose for one finding on one affected address; a blank or absent field keeps it as found. */
export type RetestChoice = { finding: number; found_at?: string; address?: string; note?: string };
export type RetestPlace = { tier: string; stand: string };
export type RetestEnvironment = RetestPlace & { label: string; production: boolean };
export type RetestRow = {
  finding: number;
  title: string;
  severity: Severity;
  found_at: string;
  address: string;
  /** Where else the target serves the same asset. */
  places: (RetestPlace & { address: string })[];
  /** Why it cannot be re-tested at `address`; blank when it can. */
  refusal: string;
};
export type RetestPreview = RetestPlace & {
  project: string;
  /** The source version that would be scanned; blank for findings re-tested against a running system. */
  version: string;
  queueNotice: string;
  rows: RetestRow[];
  /** Null for findings re-tested in the source, which have no environment to choose. */
  environments: RetestEnvironment[] | null;
  /** Why the request as a whole would be refused; blank when it would be accepted. */
  refusal: string;
};

type PlannedApi = {
  project: string;
  version: string;
  queue_notice: string;
  findings: Omit<RetestRow, "places" | "refusal">[];
  outcome_url: string | null;
};
type ReceiptApi = RetestPlace & {
  findings: Pick<RetestRow, "address" | "places" | "refusal">[];
  environments: RetestEnvironment[];
  refusal: string;
};
type OutcomeApi = TaskStatus & {
  accepted: boolean;
  receipt?: ReceiptApi;
  refusal?: { code?: string; message?: string };
};

function previewOf(planned: PlannedApi, receipt: ReceiptApi | null): RetestPreview {
  return {
    project: planned.project,
    version: planned.version,
    queueNotice: planned.queue_notice,
    tier: receipt?.tier ?? "",
    stand: receipt?.stand ?? "",
    environments: receipt?.environments ?? null,
    refusal: receipt?.refusal ?? "",
    rows: planned.findings.map((row, index) => {
      const answered = receipt?.findings[index];
      return {
        ...row,
        address: answered?.address || row.address,
        places: answered?.places ?? [],
        refusal: answered?.refusal ?? "",
      };
    }),
  };
}

type Question = {
  planned: PlannedApi;
  resolve: (preview: RetestPreview) => void;
  reject: (reason: Error) => void;
};

/** Asks what a re-test would check. DAST findings are answered by a worker, so the promise may take a while. */
export function useRetestPreview(previewUrl: string) {
  const [question, setQuestion] = useState<Question | null>(null);
  const answer = (settle: (asked: Question) => void) => {
    if (question) settle(question);
    setQuestion(null);
  };
  useTaskOutcome<OutcomeApi>(question?.planned.outcome_url ?? null, {
    onDone: ({ accepted, receipt, refusal }) =>
      answer(({ planned, resolve, reject }) =>
        accepted && receipt
          ? resolve(previewOf(planned, receipt))
          : reject(new Error(refusal?.message || `DAST refused the request: ${refusal?.code ?? "unknown"}.`)),
      ),
    onTimeout: () => answer(({ reject }) => reject(new Error("DAST has not answered. Try again later."))),
  });

  return async (choices: RetestChoice[], place: RetestPlace): Promise<RetestPreview> => {
    const planned = await fetchJson<PlannedApi>(previewUrl, {
      method: "POST",
      body: JSON.stringify({ findings: choices, ...place, request_id: newRequestId() }),
    });
    if (!planned.outcome_url) return previewOf(planned, null);
    return new Promise((resolve, reject) => setQuestion({ planned, resolve, reject }));
  };
}
