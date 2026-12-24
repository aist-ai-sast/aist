import { useState } from "react";
import { ApiError, fetchJson, REQUEST_TIMEOUT_MS, toUserMessage } from "../../lib/api";

function deliveryError(failure) {
  const refused = failure instanceof ApiError && failure.status >= 400 && failure.status < 500;
  return new Error(
    refused
      ? `Not sent: ${toUserMessage(failure)}`
      : "Delivery is unconfirmed. Your input has been preserved.",
  );
}

/**
 * Sends operator commands and lists those AIST accepted, until each is dismissed.
 *
 * `submit` resolves once AIST accepts the command and rejects with a message for the operator.
 */
export function useQueueCommand({ commandUrl, outcomeUrl }) {
  const [sent, setSent] = useState([]);

  const submit = async (action, itemId, values, expectedRevision, requestId) => {
    try {
      await fetchJson(commandUrl, {
        method: "POST",
        body: JSON.stringify({
          action,
          item_id: itemId,
          values,
          request_id: requestId,
          expected_revision: expectedRevision,
        }),
        signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
      });
    } catch (failure) {
      throw deliveryError(failure);
    }
    const command = {
      requestId,
      label: [action, itemId].filter(Boolean).join(" · "),
      statusUrl: outcomeUrl.replace("REQUEST_ID", encodeURIComponent(requestId)),
    };
    setSent((commands) => [...commands, command]);
  };

  const dismiss = (requestId) =>
    setSent((commands) => commands.filter((command) => command.requestId !== requestId));

  return { submit, sent, dismiss };
}
