import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { Alert } from "antd";
import { AdminTheme } from "../shared/AdminTheme";
import { QueuePermission } from "./QueueActions.jsx";
import { CommandModal } from "./CommandModal.jsx";
import QueueWorkbench from "./QueueWorkbench.jsx";
import "./detail.css";

function QueueRoot({
  state,
  submit,
  dialogChanged,
  orderingChanged,
  canOperate,
}) {
  const [command, setCommand] = useState(null);
  useEffect(() => {
    dialogChanged(Boolean(command));
    return () => dialogChanged(false);
  }, [command, dialogChanged]);
  if (!state.page || !state.descriptor)
    return state.reading ? (
      <Alert showIcon message="Loading DAST queue…" />
    ) : null;
  const run = { page: state.page, descriptor: state.descriptor };
  return (
    <AdminTheme>
      <QueuePermission.Provider value={canOperate}>
        <QueueWorkbench
          run={run}
          ordering={state.ordering}
          onOrderingChange={orderingChanged}
          onCommand={(action, itemId) =>
            setCommand({
              action,
              itemId,
              revision: run.page.revision,
              requestId:
                crypto.randomUUID?.() ??
                "aist-" +
                  Array.from(
                    crypto.getRandomValues(new Uint8Array(16)),
                    (value) => value.toString(16).padStart(2, "0"),
                  ).join(""),
            })
          }
        />
        <CommandModal
          run={run}
          command={command}
          onClose={() => setCommand(null)}
          onSubmit={submit}
        />
      </QueuePermission.Provider>
    </AdminTheme>
  );
}

export function mount(container, callbacks) {
  const root = createRoot(container);
  return {
    update(state) {
      root.render(
        <QueueRoot
          state={{ ...state }}
          submit={callbacks.submit}
          dialogChanged={callbacks.dialogChanged}
          orderingChanged={callbacks.orderingChanged}
          canOperate={callbacks.canOperate}
        />,
      );
    },
    destroy() {
      root.unmount();
    },
  };
}
