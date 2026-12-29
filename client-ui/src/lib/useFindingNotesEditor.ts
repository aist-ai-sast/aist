import { useState } from "react";

import { useToast } from "../components/ToastProvider";
import { useAddFindingNote } from "./mutations";
import { useFindingNotes } from "./queries";

/** A finding's notes and the one being written. */
export function useFindingNotesEditor(findingId: number) {
  const [note, setNote] = useState("");
  const toast = useToast();
  const query = useFindingNotes(findingId);
  const addNote = useAddFindingNote();
  const ready = !addNote.isPending && note.trim().length > 0;

  const submit = () => {
    if (!ready) return;
    // Consume the draft on click, before React Query publishes the pending state.
    setNote("");
    addNote.mutate(
      { id: findingId, entry: note },
      {
        onSuccess: () => {
          toast.push("Note added.", "success");
        },
        onError: (error) => {
          setNote(note);
          const message = error instanceof Error ? error.message : String(error);
          toast.push(`Failed to add note: ${message}`, "error");
        },
      },
    );
  };

  return {
    items: query.data ?? [],
    loading: query.isLoading,
    draft: addNote.isPending ? addNote.variables.entry : note,
    saving: addNote.isPending,
    ready,
    setDraft: setNote,
    submit,
  };
}

export type FindingNotesEditor = ReturnType<typeof useFindingNotesEditor>;
