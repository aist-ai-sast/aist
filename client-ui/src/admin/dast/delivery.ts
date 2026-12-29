import { useQueries } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, fetchJson, postFormData, toUserMessage } from "../../lib/api";
import {
  DELETE_ACTION, onboardingErrorText, type OnboardingAction, type OnboardingDecision, type OnboardingDocument, type OnboardingReceipt,
} from "../../lib/dastOnboarding";
import { newRequestId } from "../../lib/requestId";

const RECEIPT_INTERVAL_MS = 2_000;

export type SendAction = (
  action: OnboardingAction,
  values: Record<string, unknown>,
  file?: File | File[],
) => Promise<void>;

export type Operation = {
  taskId: string;
  decision: OnboardingDecision;
  file?: File | File[];
  state: "sending" | "unconfirmed" | "awaiting";
};
type Settle = { resolve: () => void; reject: (error: Error) => void };

function refused(failure: unknown): failure is ApiError {
  return failure instanceof ApiError && failure.status >= 400 && failure.status < 500
    && ![408, 429].includes(failure.status);
}

function deliver(url: string, { decision, file }: Operation): Promise<OnboardingReceipt> {
  if (!file)
    return fetchJson<OnboardingReceipt>(url, {
      method: decision.action === DELETE_ACTION ? "DELETE" : "POST",
      body: JSON.stringify(decision),
    });
  const form = new FormData();
  form.append("command", JSON.stringify(decision));
  if (Array.isArray(file)) file.forEach((item) => form.append("attachments", item));
  else form.append("attachment", file);
  return postFormData<OnboardingReceipt>(url, form);
}

/** Commands keep one identity until DAST accepts or refuses them, however often delivery is retried. */
export function useDelivery({ taskUrl, receiptUrl, active, onSettled }: {
  taskUrl: (taskId: string) => string;
  receiptUrl: (taskId: string, requestId: string) => string;
  active: boolean;
  onSettled: (error: string) => void;
}) {
  const [operations, setOperations] = useState<Operation[]>([]);
  const waiting = useRef(new Map<string, Settle>());

  const settle = useCallback((requestId: string, error: string) => {
    const promise = waiting.current.get(requestId);
    if (!promise) return;
    waiting.current.delete(requestId);
    setOperations((current) => current.filter((item) => item.decision.request_id !== requestId));
    if (error) promise.reject(new Error(error));
    else promise.resolve();
    onSettled(error);
  }, [onSettled]);

  const read = useCallback((receipt: OnboardingReceipt) => {
    if (receipt.state !== "pending") settle(receipt.request_id, receipt.state === "accepted" ? "" : onboardingErrorText(receipt.error_code) || "DAST refused this request.");
  }, [settle]);

  const transmit = useCallback(async (operation: Operation) => {
    const id = operation.decision.request_id;
    const mark = (state: Operation["state"]) => setOperations((current) =>
      current.map((item) => item.decision.request_id === id ? { ...item, state } : item));
    mark("sending");
    try {
      const receipt = await deliver(taskUrl(operation.taskId), operation);
      mark("awaiting");
      read(receipt);
    } catch (failure) {
      if (refused(failure)) settle(id, toUserMessage(failure));
      else mark("unconfirmed");
    }
  }, [taskUrl, read, settle]);

  const send = useCallback((
    taskId: string, document: OnboardingDocument | undefined, ...[action, values, file]: Parameters<SendAction>
  ) => new Promise<void>((resolve, reject) => {
    const operation: Operation = {
      taskId,
      file,
      state: "sending",
      decision: structuredClone({
        request_id: newRequestId(),
        action: action.id,
        values,
        context: action.context ?? {},
        descriptor_digest: document?.descriptor_digest ?? "",
      }),
    };
    waiting.current.set(operation.decision.request_id, { resolve, reject });
    setOperations((current) => [...current, operation]);
    void transmit(operation);
  }), [transmit]);

  const receipts = useQueries({
    queries: operations.map(({ taskId, decision, state }) => ({
      queryKey: ["dast-onboarding-receipt", decision.request_id],
      queryFn: () => fetchJson<OnboardingReceipt>(receiptUrl(taskId, decision.request_id)),
      enabled: active && state !== "sending",
      refetchInterval: RECEIPT_INTERVAL_MS,
    })),
  });
  useEffect(() => {
    receipts.forEach(({ data }) => data && read(data));
  });

  return { operations, send, settle, retry: transmit };
}
