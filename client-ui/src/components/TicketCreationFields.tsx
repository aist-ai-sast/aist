import { useState } from "react";

import { toUserMessage } from "../lib/api";
import { SEVERITY_ORDER } from "../lib/badgeStyles";
import { useListWorkItemProviderTicketOptions } from "../lib/mutations";
import type { TicketOptionsTaskStatus } from "../lib/queries";
import { getRoute } from "../lib/routes";
import { useTaskOutcome } from "../lib/useTaskOutcome";
import type { TicketCreation } from "../types";
import Checkbox from "./Checkbox";
import SelectField from "./SelectField";
import TextInput from "./TextInput";
import { useToast } from "./ToastProvider";

export const EMPTY_TICKET_CREATION: TicketCreation = {
  enabled: false,
  project_key: "",
  issue_type: "",
  priority_by_severity: {},
  link_created_tickets: false,
};

function asOptions(names: string[]) {
  return names.map((name) => ({ value: name, label: name }));
}

/** A saved provider's ticket creation settings; the issue types and priorities offered are read from its tracker. */
export default function TicketCreationFields({
  providerId,
  value,
  onChange,
}: {
  providerId: number;
  value: TicketCreation;
  onChange: (next: TicketCreation) => void;
}) {
  const toast = useToast();
  const listTicketOptions = useListWorkItemProviderTicketOptions();
  const [options, setOptions] = useState<TicketOptionsTaskStatus | null>(null);
  const [taskId, setTaskId] = useState<string | null>(null);
  const update = (changes: Partial<TicketCreation>) => onChange({ ...value, ...changes });

  useTaskOutcome<TicketOptionsTaskStatus>(
    taskId
      ? getRoute("work_item_provider_ticket_options_status_url", { provider_id: providerId, task_id: taskId })
      : null,
    {
      onDone: (status) => {
        setOptions(status);
        if (status.detail) toast.push(status.detail, "error");
        setTaskId(null);
      },
      onTimeout: () => {
        toast.push("Loading from the tracker did not finish. Try again.", "error");
        setTaskId(null);
      },
    },
  );

  const loading = listTicketOptions.isPending || taskId !== null;
  const savedPriorities = [
    ...new Set(Object.values(value.priority_by_severity).filter((name): name is string => Boolean(name))),
  ];
  const issueTypeOptions = asOptions(options?.issue_types ?? (value.issue_type ? [value.issue_type] : []));
  const priorityOptions = asOptions(options?.priorities ?? savedPriorities);
  const showPriorities = options ? options.priority_settable : savedPriorities.length > 0;

  async function loadOptions(issueType: string) {
    try {
      const { task_id } = await listTicketOptions.mutateAsync({
        providerId,
        projectKey: value.project_key.trim(),
        issueType,
      });
      setTaskId(task_id);
    } catch (error) {
      toast.push(toUserMessage(error), "error");
    }
  }

  function chooseIssueType(issueType: string) {
    update({ issue_type: issueType, priority_by_severity: {} });
    void loadOptions(issueType);
  }

  return (
    <div className="space-y-3 rounded-xl border border-night-500/60 p-3 sm:col-span-2">
      <div className="text-xs uppercase tracking-[0.2em] text-slate-400">Ticket creation</div>
      <Checkbox
        label="Create a ticket for each new finding when a pipeline finishes"
        checked={value.enabled}
        onChange={(e) => update({ enabled: e.target.checked })}
      />
      {value.enabled && (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <label className="text-xs text-slate-400">
            Project key
            <TextInput
              className="mt-1"
              placeholder="e.g. SEC"
              value={value.project_key}
              onChange={(e) => {
                setOptions(null);
                update({ project_key: e.target.value });
              }}
            />
          </label>
          <SelectField
            label="Issue type"
            value={value.issue_type}
            onChange={chooseIssueType}
            placeholder={options ? "Select an issue type" : "Load the project's issue types"}
            options={issueTypeOptions}
            disabled={issueTypeOptions.length === 0 || loading}
          />
          <div className="sm:col-span-2">
            <button
              type="button"
              className="aist-icon-button border-night-400/60 bg-night-700/60 text-slate-300 text-[11px] px-2.5 py-1.5"
              disabled={!value.project_key.trim() || loading}
              onClick={() => loadOptions(value.issue_type)}
            >
              {loading ? "Loading…" : "Load from tracker"}
            </button>
          </div>
          {options?.priorities_for && !options.priority_settable && (
            <p className="text-[11px] text-slate-500 sm:col-span-2">
              The tracker does not let {options.priorities_for} issues be given a priority; tickets get the
              project's default.
            </p>
          )}
          {showPriorities && (
            <div className="space-y-2 sm:col-span-2">
              <div className="text-xs text-slate-400">Ticket priority by finding severity</div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-5">
                {SEVERITY_ORDER.map((severity) => (
                  <SelectField
                    key={severity}
                    label={severity}
                    value={value.priority_by_severity[severity] ?? ""}
                    onChange={(priority) =>
                      update({ priority_by_severity: { ...value.priority_by_severity, [severity]: priority } })
                    }
                    placeholder="Tracker default"
                    clearable
                    clearLabel="Tracker default"
                    options={priorityOptions}
                  />
                ))}
              </div>
            </div>
          )}
        </div>
      )}
      <Checkbox
        label="Link created tickets to their findings as work items"
        checked={value.link_created_tickets}
        onChange={(e) => update({ link_created_tickets: e.target.checked })}
      />
    </div>
  );
}
