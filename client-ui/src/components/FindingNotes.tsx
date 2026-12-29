import type { FindingNotesEditor } from "../lib/useFindingNotesEditor";
import type { ProjectAction } from "../types";
import NoteText from "./NoteText";
import PermissionGate from "./PermissionGate";

type FindingNotesProps = {
  notes: FindingNotesEditor;
  projectActions?: ProjectAction[];
  embedded?: boolean;
};

export default function FindingNotes({ notes, projectActions, embedded = false }: FindingNotesProps) {
  const displayNotes = embedded ? notes.items.slice(0, 5) : notes.items;

  return (
    <div className="mt-4 space-y-3">
      <PermissionGate action="finding_edit" projectActions={projectActions}>
        <div className="space-y-2">
          <textarea
            className="w-full rounded-xl border border-night-500 bg-night-900 px-3 py-2 text-xs text-slate-200 outline-none focus-visible:outline-none focus-visible:ring-0 focus-visible:border-brand-600"
            rows={3}
            placeholder="Add notes for this finding..."
            value={notes.draft}
            disabled={notes.saving}
            onChange={(event) => notes.setDraft(event.target.value)}
          />
          <div className="flex justify-end">
            <button
              className="rounded-xl border border-night-500 bg-transparent px-3 py-2 text-xs text-white inline-flex items-center gap-2 disabled:opacity-50"
              onClick={notes.submit}
              disabled={!notes.ready}
            >
              Add Notes
            </button>
          </div>
        </div>
      </PermissionGate>
      <div className="space-y-2 text-xs text-slate-300">
        {notes.loading ? (
          <div>Loading notes...</div>
        ) : displayNotes.length > 0 ? (
          displayNotes.map((item) => (
            <div key={item.id} className="rounded-lg border border-night-500 bg-night-900 px-3 py-2">
              <div className="text-slate-400">
                {item.user_display ??
                  item.author_name ??
                  item.author?.username ??
                  ([item.author?.first_name, item.author?.last_name].filter(Boolean).join(" ") || "Unknown")} ·{" "}
                {item.date ? new Date(item.date).toLocaleString() : ""}
              </div>
              <NoteText className="mt-1 text-slate-200" value={item.entry} />
            </div>
          ))
        ) : (
          <div>No notes yet.</div>
        )}
        {embedded && notes.items.length > displayNotes.length ? (
          <div className="text-xs text-slate-400">
            Showing first 5 notes. See full detail for more.
          </div>
        ) : null}
      </div>
    </div>
  );
}
