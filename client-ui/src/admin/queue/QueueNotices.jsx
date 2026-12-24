import React, { useEffect, useState } from "react";
import { Alert } from "antd";
import { ApiError, toUserMessage } from "../../lib/api";
import { Band } from "./Band.jsx";
import { NEWS } from "./useRunQueue.js";

const NEWS_MS = 6_000;

const NEWS_TEXT = {
  [NEWS.MOVED]: ({ detail }) => `Updated: ${detail}.`,
  [NEWS.UNCHANGED]: () => "Re-read: no item changed status.",
  [NEWS.NOTHING_NEWER]: () => "There is nothing newer to read for this run.",
  [NEWS.STILL_WAITING]: () =>
    "The gateway has not been re-read yet; the queue will update once it is.",
};

/** Why a request failed, when the server said so; a lost or timed-out request has no reason to show. */
const reason = (failure) =>
  failure instanceof ApiError && failure.status ? ` ${toUserMessage(failure)}` : "";

function droppedRows({ dropped_rows: count, dropped_ids: ids = [] }) {
  const counted = ids.length ? `${ids.join(", ")} — counted` : "They are counted";
  return {
    title: `${count} row(s) could not be read.`,
    detail: `${counted} in the totals but not listed here. The queue has probably gained a shape this page predates.`,
  };
}

/** The latest news, shown briefly. */
function News({ news }) {
  const [shown, setShown] = useState(null);
  useEffect(() => {
    setShown(news);
    const timer = setTimeout(() => setShown(null), NEWS_MS);
    return () => clearTimeout(timer);
  }, [news]);
  return shown && <Alert type="info" message={NEWS_TEXT[shown.kind](shown)} />;
}

/** What the operator should know about the queue on screen. */
export function QueueNotices({ queue }) {
  const { snapshot, run, failure, refreshError, dismissRefreshError, news } = queue;
  const lastShown = run ? "The last one read is shown. " : "";
  const capabilities = run?.descriptor?.capabilities || [];
  return (
    <>
      <div id="dq-bands" role="status" aria-live="polite">
        {failure && (
          <Band
            type="warning"
            title="AIST could not read the queue."
            detail={`${lastShown}Trying again automatically.${reason(failure)}`}
          />
        )}
        {refreshError && (
          <Band
            type="warning"
            title="Refresh was not accepted."
            detail={`The queue still updates by itself.${reason(refreshError)}`}
            onClose={dismissRefreshError}
          />
        )}
        {snapshot?.unavailable && (
          <Band
            title="This run's queue is not available."
            detail={`${lastShown}${snapshot.unavailable.detail || snapshot.unavailable.code}`}
          />
        )}
        {run && !capabilities.includes("queue:control") && (
          <Band
            title="Read-only."
            detail={`This DAST integration holds ${capabilities.join(", ") || "no queue capability"}.`}
          />
        )}
        {run?.page.dropped_rows > 0 && <Band type="warning" {...droppedRows(run.page)} />}
      </div>
      <div id="dq-notices" role="status" aria-live="polite">
        <News news={news} />
      </div>
    </>
  );
}
