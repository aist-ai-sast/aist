import React, { useState } from "react";
import { Alert } from "antd";
import { CommandModal } from "./CommandModal.jsx";
import { CommandOutcome } from "./CommandOutcome.jsx";
import { QueuePermission } from "./QueueActions.jsx";
import { QueueHeader } from "./QueueHeader.jsx";
import { QueueNotices } from "./QueueNotices.jsx";
import QueueWorkbench from "./QueueWorkbench.jsx";
import { useQueueCommand } from "./useQueueCommand.js";
import { useRunQueue } from "./useRunQueue.js";

/** `crypto.randomUUID` exists only on a secure origin; the admin may be served over plain HTTP. */
const newRequestId = () =>
  crypto.randomUUID?.() ??
  "aist-" +
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (value) =>
      value.toString(16).padStart(2, "0"),
    ).join("");

/** One DAST run's queue: it keeps itself current and sends the operator's commands. */
export default function RunQueue({
  queueUrl,
  refreshUrl,
  commandUrl,
  outcomeUrl,
  orderingParam,
  canOperate,
}) {
  const queue = useRunQueue({ queueUrl, refreshUrl, orderingParam });
  const { snapshot, run } = queue;
  const { submit, sent, dismiss } = useQueueCommand({ commandUrl, outcomeUrl });
  const [command, setCommand] = useState(null);
  return (
    <QueuePermission.Provider value={canOperate}>
      <QueueHeader queue={queue} />
      <QueueNotices queue={queue} />
      <div id="dq-command-status" role="status" aria-live="polite">
        {sent.map((sentCommand) => (
          <CommandOutcome
            key={sentCommand.requestId}
            command={sentCommand}
            onAnswered={queue.expectReadSince}
            onDismiss={dismiss}
          />
        ))}
      </div>
      {!run && snapshot?.reading && !snapshot.overdue && <Alert showIcon message="Loading DAST queue…" />}
      {run && (
        <>
          <QueueWorkbench
            run={run}
            ordering={queue.ordering}
            reordering={queue.reordering}
            onOrderingChange={queue.setOrdering}
            onCommand={(action, itemId) =>
              setCommand({
                action,
                itemId,
                revision: run.page.revision,
                requestId: newRequestId(),
              })
            }
          />
          <CommandModal
            run={run}
            command={command}
            onClose={() => setCommand(null)}
            onSubmit={submit}
          />
        </>
      )}
    </QueuePermission.Provider>
  );
}
