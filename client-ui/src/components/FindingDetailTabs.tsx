import type { ProjectAction } from "../types";
import { useState } from "react";

import type { AIResponse, Finding } from "../types";
import CodeSnippet from "./CodeSnippet";
import StepsToReproduce from "./StepsToReproduce";
import { isDastFinding } from "../lib/findingStatus";
import { useFindingNotesEditor } from "../lib/useFindingNotesEditor";
import { useFindingTimeline } from "../lib/queries";
import { ACCENT_SELECTED_CLASS } from "../lib/uiClasses";
import { EMPTY_TAG_FILTER, type TagFilterValue } from "../lib/tagFilter";
import FindingAiAssessment from "./FindingAiAssessment";
import FindingHistory from "./FindingHistory";
import FindingNotes from "./FindingNotes";
import FindingOverview from "./FindingOverview";
import {
  AiIcon, CodeEvidenceIcon, HistoryIcon, NotesIcon, OverviewIcon, WorkItemsIcon, type FindingIcon,
} from "./findingIcons";
import WorkItemsPanel from "./WorkItemsPanel";

type FindingDetailTabsProps = {
  finding: Finding;
  projectActions?: ProjectAction[];
  aiResponse?: AIResponse | null;
  embedded?: boolean;
  tagFilter?: TagFilterValue;
  onTagFilterChange?: (value: TagFilterValue) => void;
  selectedCwe?: string;
  onToggleCwe?: (cwe: string) => void;
};

type TabId = "overview" | "ai" | "code" | "notes" | "history" | "work_items";

const tabs: Array<{ id: TabId; label: string; Icon: FindingIcon }> = [
  { id: "overview", label: "Overview", Icon: OverviewIcon },
  { id: "ai", label: "AI Assessment", Icon: AiIcon },
  { id: "code", label: "Code", Icon: CodeEvidenceIcon },
  { id: "notes", label: "Notes", Icon: NotesIcon },
  { id: "history", label: "History", Icon: HistoryIcon },
  { id: "work_items", label: "Work Items", Icon: WorkItemsIcon },
];

export default function FindingDetailTabs({
  finding,
  projectActions,
  aiResponse,
  embedded = false,
  tagFilter = EMPTY_TAG_FILTER,
  onTagFilterChange,
  selectedCwe,
  onToggleCwe,
}: FindingDetailTabsProps) {
  const [tab, setTab] = useState<TabId>("overview");
  // Held here, above the tabs, so a draft and a note being saved outlive a switch to another tab.
  const notes = useFindingNotesEditor(finding.id);
  const timeline = useFindingTimeline(finding.id);
  const isDast = isDastFinding(finding);

  return (
    <div>
      <div className="flex flex-wrap gap-2">
        {tabs.map((item) => (
          <button
            key={item.id}
            type="button"
            className={[
              "inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs",
              tab === item.id
                ? ACCENT_SELECTED_CLASS
                : "border-night-500 bg-night-900 text-slate-300",
            ].join(" ")}
            onClick={() => setTab(item.id)}
          >
            <item.Icon />
            {item.id === "code" && isDast ? "Steps to reproduce" : item.label}
          </button>
        ))}
      </div>

      {tab === "overview" ? (
        <FindingOverview
          finding={finding}
          projectActions={projectActions}
          embedded={embedded}
          tagFilter={tagFilter}
          onTagFilterChange={onTagFilterChange}
          selectedCwe={selectedCwe}
          onToggleCwe={onToggleCwe}
        />
      ) : null}

      {tab === "ai" ? <FindingAiAssessment aiResponse={aiResponse} /> : null}

      {tab === "code" ? (
        <div className="mt-4 space-y-4">
          {isDast ? null : (
            <CodeSnippet
              filePath={finding.filePath}
              sourceFileLink={finding.sourceFileLink}
              line={finding.line}
            />
          )}
          {isDast || finding.reproductionSteps?.length || finding.blockingPrecondition?.length ? (
            <StepsToReproduce
              steps={finding.reproductionSteps}
              text={finding.stepsToReproduce}
              missing={finding.blockingPrecondition}
            />
          ) : null}
        </div>
      ) : null}

      {tab === "notes" ? <FindingNotes notes={notes} projectActions={projectActions} embedded={embedded} /> : null}

      {tab === "history" ? <FindingHistory timeline={timeline} embedded={embedded} /> : null}

      {tab === "work_items" ? (
        <div className="mt-4">
          <WorkItemsPanel findingId={finding.id} projectActions={projectActions} />
        </div>
      ) : null}
    </div>
  );
}
