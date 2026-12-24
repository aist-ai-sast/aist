import React from "react";
import { toUserMessage } from "../../lib/api";
import { useTaskOutcome } from "../../lib/useTaskOutcome";
import { Band } from "./Band.jsx";

function wording({ data: outcome, error, timedOut }) {
  if (outcome?.done && outcome.accepted) {
    const { status = "applied", before_revision: before, revision } = outcome.receipt || {};
    return { type: "success", detail: `Receipt: ${status} · revision ${before}→${revision}.` };
  }
  if (outcome?.done) {
    const { code = "unknown", field, message = "" } = outcome.refusal || {};
    return { type: "error", detail: `Refused: ${code}${field ? ` (${field})` : ""} — ${message}` };
  }
  if (error)
    return {
      type: "warning",
      detail: `Sent, but its result could not be read. ${toUserMessage(error)}`,
    };
  if (timedOut)
    return {
      type: "warning",
      detail: "Sent, but no receipt has arrived. The queue will show the result once the gateway answers.",
    };
  return { type: "info", detail: "Sent. Waiting for the gateway's receipt…" };
}

/** What became of one sent command; `onAnswered` is told once when the gateway's answer was stored. */
export function CommandOutcome({ command, onAnswered, onDismiss }) {
  const outcome = useTaskOutcome(command.statusUrl, {
    onDone: ({ answered_at: answeredAt }) => onAnswered(answeredAt),
  });
  return (
    <Band
      {...wording(outcome)}
      title={command.label}
      onClose={() => onDismiss(command.requestId)}
    />
  );
}
