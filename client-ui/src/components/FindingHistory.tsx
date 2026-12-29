import type { useFindingTimeline } from "../lib/queries";
import type { FindingTimelineEvent } from "../types";
import NoteText from "./NoteText";

const EMBEDDED_HISTORY_ITEMS_LIMIT = 8;
const HISTORY_BADGE_LABEL: Record<FindingTimelineEvent["eventType"], string> = {
  finding_created: "Created",
  finding_processed: "Processed",
  finding_note_added: "Comment",
};

type FindingHistoryProps = {
  timeline: ReturnType<typeof useFindingTimeline>;
  embedded?: boolean;
};

export default function FindingHistory({ timeline, embedded = false }: FindingHistoryProps) {
  return (
    <div className="mt-4 space-y-3">
      {timeline.isLoading ? (
        <div className="rounded-xl border border-night-500 bg-night-900 px-4 py-3 text-sm text-slate-400">
          Loading history...
        </div>
      ) : timeline.isError ? (
        <div className="rounded-xl border border-danger-500/30 bg-night-900 px-4 py-3 text-sm text-danger-200">
          Failed to load history.
        </div>
      ) : timeline.data && timeline.data.length > 0 ? (
        <div className="space-y-0 overflow-hidden rounded-xl border border-night-500 bg-night-900">
          {(embedded ? timeline.data.slice(0, EMBEDDED_HISTORY_ITEMS_LIMIT) : timeline.data).map((event) => (
            <div
              key={event.id}
              className="grid grid-cols-[20px_minmax(0,1fr)] gap-3 border-b border-night-500/80 px-4 py-3 last:border-b-0"
            >
              <div className="relative flex justify-center">
                <span className="absolute inset-y-0 left-1/2 -translate-x-1/2 w-px bg-night-400/60 last:hidden" aria-hidden="true" />
                <span className="relative mt-1.5 inline-block h-2.5 w-2.5 rounded-full bg-brand-500/90" />
              </div>
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
                  <span className="rounded-full border border-night-500 bg-night-800 px-2 py-0.5 text-[11px] uppercase tracking-[0.12em] text-slate-300">
                    {HISTORY_BADGE_LABEL[event.eventType]}
                  </span>
                  <span>{event.owner || "System"}</span>
                  <span>•</span>
                  <span>{new Date(event.happenedAt).toLocaleString()}</span>
                </div>
                {event.eventType === "finding_note_added" ? (
                  <NoteText className="mt-2 text-sm text-slate-100" value={event.details || "Updated"} />
                ) : (
                  <>
                    <div className="mt-2 text-sm text-slate-100 break-words">{event.details || "Updated"}</div>
                    <div className="mt-2 text-xs text-slate-400">
                      Severity: <span className="text-slate-200">{event.severity || "Unknown"}</span>
                    </div>
                  </>
                )}
              </div>
            </div>
          ))}
        </div>
      ) : (
        <div className="rounded-xl border border-night-500 bg-night-900 px-4 py-3 text-sm text-slate-400">
          No history yet.
        </div>
      )}
      {embedded && timeline.data && timeline.data.length > EMBEDDED_HISTORY_ITEMS_LIMIT ? (
        <div className="text-xs text-slate-400">
          Showing latest {EMBEDDED_HISTORY_ITEMS_LIMIT} events. Open full detail for complete history.
        </div>
      ) : null}
    </div>
  );
}
