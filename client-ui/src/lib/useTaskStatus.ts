import { useQuery, useQueryClient } from "@tanstack/react-query";

import { fetchJson, REQUEST_TIMEOUT_MS } from "./api";

/** A dispatched task's status as a status endpoint reports it; ``done`` once its outcome is final. */
export type TaskStatus = {
  state: string;
  done: boolean;
};

const TASK_POLL_INTERVAL_MS = 2000;
/** Polls of a task that never reports done before it is given up on: five minutes. */
const TASK_POLL_LIMIT = 150;

/** How many times a status query has been answered, with a status or with an error. */
function pollCount(state: { dataUpdateCount: number; errorUpdateCount: number }) {
  return state.dataUpdateCount + state.errorUpdateCount;
}

/**
 * Polls a dispatched task's status URL until the backend reports it done, at most ``TASK_POLL_LIMIT`` times
 * whether a poll is answered or fails; ``timedOut`` once the limit passed without it, ``error`` while the
 * latest poll failed. It polls in a hidden tab too and never re-reads a final status, because a backend
 * keeps a finished task's status only for a while.
 */
export function useTaskStatus<T extends TaskStatus>(
  statusUrl: string | null,
): { data?: T; error: Error | null; timedOut: boolean } {
  const queryKey = ["task-status", statusUrl];
  const query = useQuery({
    queryKey,
    queryFn: () => fetchJson<T>(statusUrl!, { signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS) }),
    enabled: Boolean(statusUrl),
    retry: false,
    staleTime: (current) => (current.state.data?.done ? Infinity : 0),
    // Every answer re-renders, an unchanged pending status included.
    notifyOnChangeProps: ["data", "dataUpdatedAt", "errorUpdatedAt"],
    refetchInterval: (current) =>
      current.state.data?.done || pollCount(current.state) >= TASK_POLL_LIMIT ? false : TASK_POLL_INTERVAL_MS,
    refetchIntervalInBackground: true,
  });
  const state = useQueryClient().getQueryState(queryKey);
  const polls = state ? pollCount(state) : 0;
  return {
    data: query.data,
    error: query.error,
    timedOut: Boolean(statusUrl) && !query.data?.done && polls >= TASK_POLL_LIMIT,
  };
}
