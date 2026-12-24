import { useEffect, useRef } from "react";

import { useTaskStatus, type TaskStatus } from "./useTaskStatus";

type TaskOutcomeHandlers<T> = {
  onDone: (status: T) => void;
  onTimeout?: () => void;
};

/**
 * Follows the task whose status ``statusUrl`` reports, and calls ``onDone`` once with its final status, or
 * ``onTimeout`` once when it has not finished after the poll limit. A null URL follows nothing. Returns the
 * status being followed.
 */
export function useTaskOutcome<T extends TaskStatus>(statusUrl: string | null, handlers: TaskOutcomeHandlers<T>) {
  const status = useTaskStatus<T>(statusUrl);
  const { data, timedOut } = status;
  const latestHandlers = useRef(handlers);
  latestHandlers.current = handlers;
  const done = Boolean(data?.done);

  useEffect(() => {
    if (!statusUrl) return;
    if (done && data) latestHandlers.current.onDone(data);
    else if (timedOut) latestHandlers.current.onTimeout?.();
  }, [statusUrl, done, timedOut]);

  return status;
}
