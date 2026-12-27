import React, { useEffect, useState } from "react";
import { formatAge } from "../../lib/dateDisplay";
import { Icon, KIND, TermTag, term } from "./terms.jsx";

function freshness({ snapshot, finished, refreshing }, fetchedAt) {
  if (!snapshot) return "";
  if (!fetchedAt) {
    if (snapshot.overdue) return "the gateway has not been read yet";
    return snapshot.reading ? "reading the queue…" : "queue not read yet";
  }
  const read = `queue read ${formatAge(fetchedAt)}`;
  if (finished) return `${read} · finished, not re-read`;
  if (snapshot.overdue) return `${read} · the gateway has not been re-read since`;
  return refreshing || snapshot.stale ? `${read} · a fresh read is on its way` : read;
}

function RunState({ run, unavailable }) {
  if (unavailable) return <TermTag id="dq-state" term={{ label: "unavailable" }} />;
  if (!run) return <TermTag id="dq-state" term={{ label: "loading…", icon: "clock" }} />;
  const state = term(run, KIND.runState, run.page.run_state);
  const queue = term(run, KIND.status, run.page.state);
  // The run's own lifecycle leads: a finished run with no pause still reports its queue as active.
  return (
    <TermTag
      id="dq-state"
      term={{ ...state, label: `${state.label} · queue ${queue.label}`, help: "" }}
      title={[state.help, queue.help].filter(Boolean).join("\n\n")}
    />
  );
}

/** The queue's state, how old the queue on screen is, and the operator's own Refresh. */
export function QueueHeader({ queue }) {
  const { snapshot, run, failure, finished, refresh, refreshPending, refreshing } = queue;
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1_000);
    return () => clearInterval(timer);
  }, []);
  const fetchedAt = (run || snapshot)?.fetched_at;
  const elapsed = fetchedAt && !finished ? (now - Date.parse(fetchedAt)) / 1_000 : 0;
  const due = Math.min(Math.max(elapsed / (snapshot?.refresh_seconds || Infinity), 0), 1);
  return (
    <header className="wb-header">
      <div>
        <h2>DAST queue</h2>
        <RunState
          run={run}
          unavailable={Boolean(snapshot ? snapshot.unavailable : failure)}
        />
      </div>
      <div className="dq-refresh-group">
        <span id="dq-revision" className="text-muted">
          {run && `revision ${run.page.revision}`}
        </span>
        <span id="dq-fresh" className="text-muted">
          {freshness(queue, fetchedAt)}
        </span>
        <button
          type="button"
          id="dq-refresh"
          className="btn btn-secondary btn-xs refresh"
          title="Asks for a fresh read now. The queue also updates by itself."
          aria-busy={refreshing}
          disabled={refreshPending}
          onClick={refresh}
        >
          <span className="tick" style={{ width: `${(due * 100).toFixed(1)}%` }} />
          <Icon name="refresh" spin={refreshing} /> Refresh
        </button>
      </div>
    </header>
  );
}
