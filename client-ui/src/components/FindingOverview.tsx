import { useId, type ReactNode } from "react";

import { inferMarkdownStructure } from "../lib/dastNarrative";
import { parseReferences } from "../lib/findingReferences";
import { isDastFinding } from "../lib/findingStatus";
import { toUserMessage } from "../lib/api";
import { useUpdateFindingTags } from "../lib/mutations";
import { useFinding, useFindingTagsByProject } from "../lib/queries";
import { onlyTag, tagFilterState, toggleTagState, type TagFilterValue } from "../lib/tagFilter";
import { ACCENT_SELECTED_CLASS } from "../lib/uiClasses";
import type { Finding, ProjectAction } from "../types";
import CweTooltip from "./CweTooltip";
import DescriptionBlock from "./DescriptionBlock";
import EditableTagRow from "./EditableTagRow";
import ExternalReference from "./ExternalReference";
import FindingTagChip from "./FindingTagChip";
import {
  CodeEvidenceIcon, DetailsIcon, FileIcon, GaugeIcon, GlobeIcon, ImpactIcon, LinkIcon, MitigationIcon, OverviewIcon,
  ParameterIcon, ShieldIcon, type FindingIcon,
} from "./findingIcons";
import { useToast } from "./ToastProvider";

type FindingOverviewProps = {
  finding: Finding;
  projectActions?: ProjectAction[];
  embedded: boolean;
  tagFilter: TagFilterValue;
  onTagFilterChange?: (value: TagFilterValue) => void;
  selectedCwe?: string;
  onToggleCwe?: (cwe: string) => void;
};

type Detail = { label: string; Icon: FindingIcon; content: ReactNode };

const ICON_SIZE = "h-4 w-4";

/** Some scanners copy the impact or fix into the description as a block of its own; show that text once. */
function repeats(description: string | null | undefined, part: string) {
  const lines = (text: string) => `\n${text.trim().split("\n").map((line) => line.trim()).join("\n")}\n`;
  return Boolean(description) && lines(description ?? "").includes(lines(part));
}

function OverviewSection({ title, Icon, tone, children }: { title: string; Icon: FindingIcon; tone: string; children: ReactNode }) {
  const headingId = useId();
  return (
    <section aria-labelledby={headingId} className="overflow-hidden rounded-xl border border-night-500 bg-night-900">
      <h2 id={headingId} className="flex items-center gap-2 border-b border-night-500 bg-night-800/70 px-4 py-2.5 text-sm font-semibold text-white">
        <span className={tone}><Icon className={ICON_SIZE} /></span>
        {title}
      </h2>
      <div className="px-4 py-4">{children}</div>
    </section>
  );
}

function Mono({ children }: { children: ReactNode }) {
  return <span className="break-all font-mono text-xs">{children}</span>;
}

function FindingTags({ finding, projectActions, tagFilter, onTagFilterChange }: Pick<FindingOverviewProps, "finding" | "projectActions" | "tagFilter" | "onTagFilterChange">) {
  const toast = useToast();
  const detailQuery = useFinding(finding.id);
  // Both lists must come from one payload, or a chip locks on stale information.
  const tagSource = finding.tags && finding.tags.length > 0 ? finding : detailQuery.data;
  const resolvedTags = tagSource?.tags ?? [];
  const resolvedProjectTags = tagSource?.projectTags ?? [];
  const tagsLoading = !finding.tags?.length && detailQuery.isLoading;
  const availableTagsQuery = useFindingTagsByProject();
  const updateFindingTags = useUpdateFindingTags();

  const saveTags = (tags: string[]) => {
    updateFindingTags.mutate(
      { id: finding.id, tags },
      { onError: (error) => toast.push(toUserMessage(error), "error") },
    );
  };

  if (resolvedTags.length || projectActions !== undefined) {
    return (
      <div>
        <div className="text-xs uppercase tracking-[0.2em] text-slate-400">Tags</div>
        <div className="mt-2">
          <EditableTagRow
            tags={resolvedTags}
            inheritedTags={resolvedProjectTags}
            suggestions={availableTagsQuery.data?.names ?? []}
            action="finding_edit"
            projectActions={projectActions}
            pending={updateFindingTags.isPending}
            size="md"
            ownerLabel={`finding ${finding.id}`}
            onChange={saveTags}
            renderTag={
              onTagFilterChange
                ? (tag, controls) => (
                    <FindingTagChip
                      tag={tag}
                      state={tagFilterState(tagFilter, tag)}
                      onInclude={() => onTagFilterChange(toggleTagState(tagFilter, tag, "include"))}
                      onExclude={() => onTagFilterChange(toggleTagState(tagFilter, tag, "exclude"))}
                      onOnly={() => onTagFilterChange(onlyTag(tagFilter, tag))}
                      onRemove={controls.onRemove}
                      locked={controls.locked}
                      lockedReason={controls.lockedReason}
                    />
                  )
                : undefined
            }
          />
        </div>
      </div>
    );
  }
  return <div className="text-xs text-slate-500">{tagsLoading ? "Loading tags..." : "No tags available."}</div>;
}

function cweContent(cwe: number, { embedded, selectedCwe, onToggleCwe }: Pick<FindingOverviewProps, "embedded" | "selectedCwe" | "onToggleCwe">) {
  if (!embedded) return <CweTooltip cwe={cwe} />;
  return (
    <button
      type="button"
      className={[
        "rounded-full border px-3 py-1 text-xs transition",
        selectedCwe === String(cwe)
          ? ACCENT_SELECTED_CLASS
          : "border-night-500 bg-night-900 text-slate-200 hover:border-brand-600/40",
      ].join(" ")}
      onClick={() => onToggleCwe?.(String(cwe))}
    >
      <CweTooltip cwe={cwe} />
    </button>
  );
}

function technicalDetails({ finding, embedded, selectedCwe, onToggleCwe }: FindingOverviewProps): Detail[] {
  const details: Detail[] = [];
  const add = (label: string, Icon: FindingIcon, content: ReactNode) => details.push({ label, Icon, content });
  const endpoints = finding.affectedEndpoints ?? [];
  const references = parseReferences(finding.references);
  const hasScore = typeof finding.cvssv3Score === "number";

  if (finding.filePath) {
    add("Location", FileIcon, <Mono>{finding.filePath}{finding.line ? `:${finding.line}` : ""}</Mono>);
  }
  if (endpoints.length) {
    add("Affected Endpoints", GlobeIcon, (
      <ul className="space-y-1">
        {endpoints.map((endpoint) => <li key={endpoint}><Mono>{endpoint}</Mono></li>)}
      </ul>
    ));
  } else if (isDastFinding(finding)) {
    add("Affected Endpoints", GlobeIcon, <span className="text-slate-500">No endpoints reported.</span>);
  }
  if (finding.param) add("Parameter", ParameterIcon, <Mono>{finding.param}</Mono>);
  if (finding.payload) add("Payload", CodeEvidenceIcon, <Mono>{finding.payload}</Mono>);
  if (finding.cvssv3 || hasScore) {
    add("CVSS", GaugeIcon, (
      <>
        {hasScore ? <span className="mr-2 font-semibold">{finding.cvssv3Score}</span> : null}
        {finding.cvssv3 ? <span className="break-all font-mono text-xs text-slate-400">{finding.cvssv3}</span> : null}
      </>
    ));
  }
  if (finding.cwe) add("CWE", ShieldIcon, cweContent(finding.cwe, { embedded, selectedCwe, onToggleCwe }));
  if (references.length) {
    add("References", LinkIcon, (
      <ul className="space-y-1">
        {references.map((reference, index) => (
          <li key={`${index}-${reference}`}>
            <ExternalReference value={reference} className="break-all text-brand-200 hover:text-brand-100" />
          </li>
        ))}
      </ul>
    ));
  }
  return details;
}

export default function FindingOverview(props: FindingOverviewProps) {
  const { finding, projectActions, tagFilter, onTagFilterChange } = props;
  const details = technicalDetails(props);
  return (
    <div className="mt-4 space-y-4">
      <FindingTags finding={finding} projectActions={projectActions} tagFilter={tagFilter} onTagFilterChange={onTagFilterChange} />
      <OverviewSection title="Description" Icon={OverviewIcon} tone="text-brand-500">
        <DescriptionBlock value={finding.description} nested />
      </OverviewSection>
      {finding.impact && !repeats(finding.description, finding.impact) ? (
        <OverviewSection title="Impact" Icon={ImpactIcon} tone="text-amber-400">
          <DescriptionBlock value={inferMarkdownStructure(finding.impact)} nested />
        </OverviewSection>
      ) : null}
      {finding.mitigation && !repeats(finding.description, finding.mitigation) ? (
        <OverviewSection title="Mitigation" Icon={MitigationIcon} tone="text-emerald-400">
          <DescriptionBlock value={inferMarkdownStructure(finding.mitigation)} nested />
        </OverviewSection>
      ) : null}
      {details.length ? (
        <OverviewSection title="Technical details" Icon={DetailsIcon} tone="text-slate-400">
          <dl className="-my-3 divide-y divide-night-500 text-sm text-slate-200">
            {details.map(({ label, Icon, content }) => (
              <div key={label} className="flex flex-wrap gap-x-4 gap-y-1 py-3">
                <dt className="flex w-44 shrink-0 items-center gap-2 self-start text-slate-400"><Icon className={ICON_SIZE} />{label}</dt>
                <dd className="min-w-[14rem] flex-1">{content}</dd>
              </div>
            ))}
          </dl>
        </OverviewSection>
      ) : null}
    </div>
  );
}
