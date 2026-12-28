import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef } from "react";
import { fetchJson } from "../../lib/api";
import {
  placedOnboardingDocument, unsupportedOnboardingRequirements, type OnboardingDocument, type OnboardingSummary, type OnboardingTask,
} from "../../lib/dastOnboarding";
import type { SendAction } from "./delivery";

export const REFRESH_INTERVAL_MS = 3_000;

/** The task's document as DAST last sent it, and the commands that may be sent from it now. */
export function useTaskDocument({ task: { id, document_version: version }, url, active, available, send }: {
  task: OnboardingSummary;
  url: string;
  active: boolean;
  /** Whether the task itself takes commands: it is listed, stays, and has none under way. */
  available: boolean;
  send: (taskId: string, document: OnboardingDocument, ...command: Parameters<SendAction>) => Promise<void>;
}) {
  // One query for the task, not one per version: a failed read then keeps the last document and the input typed over it.
  const { data, isError, refetch } = useQuery({
    queryKey: ["dast-onboarding-document", id],
    queryFn: async () => ({ version, document: (await fetchJson<OnboardingTask>(url)).document }),
    enabled: active,
    staleTime: Infinity,
    refetchInterval: (query) => query.state.status === "error" && REFRESH_INTERVAL_MS,
  });
  const outdated = data !== undefined && data.version !== version;
  useEffect(() => {
    if (active && outdated) void refetch();
  }, [active, outdated, version, refetch]);
  const document = useMemo(() => data && "descriptor_digest" in data.document
    ? placedOnboardingDocument(data.document as OnboardingDocument) : undefined, [data]);
  const unsupported = useMemo(() => document ? unsupportedOnboardingRequirements(document) : [], [document]);
  const ready = available && !isError && !unsupported.length;
  const current = useRef({ document, ready });
  current.current = { document, ready };
  const dispatch = useMemo<SendAction>(() => (...command) => {
    const { document, ready } = current.current;
    if (!document || !ready) return Promise.reject(new Error("Refresh the task before sending another command."));
    return send(id, document, ...command);
  }, [id, send]);
  return { document, unsupported, isError, ready, dispatch };
}
