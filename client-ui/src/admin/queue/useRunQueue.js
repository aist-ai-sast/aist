import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { fetchJson, REQUEST_TIMEOUT_MS } from "../../lib/api";
import { whatMoved } from "./whatMoved.js";

const POLL_MS = 10_000;
/** While a newer snapshot is expected. */
const AWAITING_POLL_MS = 3_000;
const AWAITING_LIMIT_MS = 30_000;

/** What a read or a Refresh told the operator beyond the queue itself. */
export const NEWS = {
  MOVED: "moved",
  UNCHANGED: "unchanged",
  NOTHING_NEWER: "nothing-newer",
  STILL_WAITING: "still-waiting",
};

/** A finished run's queue changes only when an operator commands it; it is stale until that shows. */
const isFinished = (snapshot) => Boolean(snapshot?.page?.mutations_frozen) && !snapshot.stale;

/** When the gateway was read for this snapshot; 0 before anything was read. */
const readAt = (snapshot) => (snapshot?.fetched_at ? Date.parse(snapshot.fetched_at) : 0);

const isReadSince = (snapshot, since) => readAt(snapshot) >= Date.parse(since);

/**
 * One run's queue, kept current while the tab is visible.
 *
 * `snapshot` is AIST's latest answer, never replaced by one read earlier; `run` is the latest that
 * carried the queue, so it stays through an answer without one, and `ordering` is the order its rows
 * are in. `refresh` and `expectReadSince` read more often until a snapshot read since that moment
 * lands or the wait runs out.
 */
export function useRunQueue({ queueUrl, refreshUrl, orderingParam }) {
  const [ordering, setOrdering] = useState("");
  const [snapshot, setSnapshot] = useState(null);
  const [run, setRun] = useState(null);
  const [awaiting, setAwaiting] = useState(null);
  const [news, setNews] = useState(null);

  const client = useQueryClient();
  const queryKey = ["dast-run-queue", queueUrl, ordering];
  const queue = useQuery({
    queryKey,
    queryFn: async () => {
      const query = new URLSearchParams(ordering ? { [orderingParam]: ordering } : {});
      const answer = await fetchJson(`${queueUrl}?${query}`, {
        signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
      });
      return { ...answer, ordering };
    },
    placeholderData: keepPreviousData,
    refetchInterval: ({ state: { data } }) => {
      if (awaiting || data?.reading) return AWAITING_POLL_MS;
      return isFinished(data) ? false : POLL_MS;
    },
    // A failing read stays one retried read, so the queue on screen is kept until it succeeds.
    retry: true,
    retryDelay: POLL_MS,
    networkMode: "always",
  });
  const { data: answer } = queue;
  if (answer && answer !== snapshot && readAt(answer) >= readAt(snapshot)) {
    setSnapshot(answer);
    if (answer.page) setRun(answer);
  }

  const expectReadSince = (since) => {
    if (!isReadSince(snapshot, since)) setAwaiting({ since });
  };
  const refresh = useMutation({
    mutationFn: () =>
      fetchJson(refreshUrl, { method: "POST", signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS) }),
    networkMode: "always",
    onSuccess: async ({ requested_at: requestedAt }) => {
      if (requestedAt) expectReadSince(requestedAt);
      else setNews({ kind: NEWS.NOTHING_NEWER });
      // A read still waiting or failing would otherwise be joined instead of replaced.
      await client.cancelQueries({ queryKey });
      client.refetchQueries({ queryKey });
    },
  });

  const compared = useRef(null);
  useEffect(() => {
    const moved = whatMoved(compared.current, run);
    compared.current = run;
    const landed = awaiting && isReadSince(snapshot, awaiting.since);
    if (landed) setAwaiting(null);
    if (moved) setNews({ kind: NEWS.MOVED, detail: moved });
    else if (landed && snapshot.page) setNews({ kind: NEWS.UNCHANGED });
  }, [snapshot, run, awaiting]);

  useEffect(() => {
    if (!awaiting) return undefined;
    const timer = setTimeout(() => {
      setAwaiting(null);
      setNews({ kind: NEWS.STILL_WAITING });
    }, AWAITING_LIMIT_MS);
    return () => clearTimeout(timer);
  }, [awaiting]);

  return {
    snapshot,
    run,
    finished: isFinished(snapshot),
    failure: queue.failureReason,
    ordering: run?.ordering ?? "",
    setOrdering,
    reordering: Boolean(snapshot) && snapshot.ordering !== ordering && !queue.failureReason,
    refresh: () => refresh.mutate(),
    refreshPending: refresh.isPending,
    refreshError: refresh.error,
    dismissRefreshError: refresh.reset,
    refreshing: refresh.isPending || Boolean(awaiting),
    expectReadSince,
    news,
  };
}
