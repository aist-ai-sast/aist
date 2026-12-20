import { useMemo, useState } from "react";
import { CheckOutlined, FolderOutlined } from "@ant-design/icons";

import SelectField from "./SelectField";
import { assignmentOptions, type ProjectOption, type RoleOption, type RoleByProject } from "../lib/orgMembers";

export type { RoleByProject } from "../lib/orgMembers";

// A real (non-empty) sentinel — Radix's Select.Root treats an empty-string
// value as "nothing selected" and falls back to the placeholder, which would
// silently hide the "No access" label even though it's a meaningful,
// deliberately-chosen state here (not an unset field).
const NO_ACCESS = "none";

function isEditable(project: ProjectOption) {
  return project.allowed_actions.includes("project_operate");
}

/**
 * Searchable project-access table: one role dropdown per project ("No access"
 * revokes), plus multi-select + bulk role apply. Reused by the invite flow and
 * the Manage-access drawer.
 */
export default function ProjectAccessEditor({
  appearance = "portal",
  projects,
  roleByProject,
  onSetRole,
  disabled = false,
  roles,
  emptyLabel = "This organization has no projects.",
}: {
  appearance?: "portal" | "admin";
  projects: ProjectOption[];
  roleByProject: RoleByProject;
  onSetRole: (projectId: number, roleId: number | null) => void | boolean | Promise<void | boolean>;
  disabled?: boolean;
  roles: RoleOption[];
  emptyLabel?: string;
}) {
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [bulkRole, setBulkRole] = useState<string>(NO_ACCESS);
  const [applying, setApplying] = useState(false);
  const rowsDisabled = disabled || applying;

  function accessOptions(targets: ProjectOption[]) {
    return [{ value: NO_ACCESS, label: "No access", disabled: false }, ...assignmentOptions(roles, targets)];
  }

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return projects;
    return projects.filter((project) => project.name.toLowerCase().includes(needle));
  }, [projects, query]);

  const editable = filtered.filter(isEditable);
  const targets = projects.filter((item) => selected.has(item.id) && isEditable(item));
  const bulkOptions = accessOptions(targets);
  const bulkAllowed = bulkOptions.some((option) => option.value === bulkRole && !option.disabled);
  const allVisibleSelected = editable.length > 0 && editable.every((p) => selected.has(p.id));

  function toggle(projectId: number) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(projectId)) next.delete(projectId);
      else next.add(projectId);
      return next;
    });
  }

  function toggleAllVisible() {
    setSelected((prev) => {
      const next = new Set(prev);
      if (allVisibleSelected) editable.forEach((p) => next.delete(p.id));
      else editable.forEach((p) => next.add(p.id));
      return next;
    });
  }

  async function applyBulk() {
    const roleId = bulkRole === NO_ACCESS ? null : Number(bulkRole);
    if (!bulkAllowed) return;
    setSelected(new Set());
    // Serialize grant requests to keep large selections from flooding the API.
    setApplying(true);
    try {
      for (const project of targets) {
        if (await onSetRole(project.id, roleId) === false) break;
      }
    } finally {
      setApplying(false);
    }
  }

  if (!projects.length) {
    return <p className="project-access-empty text-xs text-slate-400">{emptyLabel}</p>;
  }

  return (
    <div className={appearance === "admin" ? "aist-project-access--admin" : "space-y-3 [color-scheme:dark]"}>
      <input
        type="text"
        className="project-access-search h-9 w-full rounded-lg border border-night-500 bg-night-800 px-3 text-xs text-slate-200 outline-none focus:border-brand-600"
        aria-label="Search projects"
        placeholder="Search projects..."
        value={query}
        onChange={(event) => setQuery(event.target.value)}
      />

      <div className="project-access-table max-h-80 overflow-y-auto rounded-xl border border-night-500/70">
        <div className="project-access-header bg-night-600 grid grid-cols-[2rem_1fr_9rem] items-center gap-2 border-b border-night-500/70 px-3 py-2 text-[11px] uppercase tracking-wide text-slate-400">
          <input
            type="checkbox"
            aria-label="Select all visible projects"
            className="accent-brand-500"
            checked={allVisibleSelected}
            onChange={toggleAllVisible}
            disabled={rowsDisabled || !editable.length}
          />
          <span>Project</span>
          <span>Access</span>
        </div>
        {filtered.map((project) => {
          const current = project.id in roleByProject ? roleByProject[project.id] : project.role_id;
          const locked = !isEditable(project);
          return (
            <div
              key={project.id}
              className="project-access-row grid grid-cols-[2rem_1fr_9rem] items-center gap-2 border-b border-night-500/40 px-3 py-2 last:border-0"
            >
              <input
                type="checkbox"
                aria-label={`Select ${project.name}`}
                className="accent-brand-500"
                checked={selected.has(project.id)}
                onChange={() => toggle(project.id)}
                disabled={rowsDisabled || locked}
              />
              <span className="project-access-name min-w-0 truncate text-sm text-slate-100">
                {appearance === "admin" ? <FolderOutlined aria-hidden /> : null}{project.name}
              </span>
              <SelectField
                appearance={appearance}
                label={`Access for ${project.name}`}
                hideLabel
                value={current === null ? NO_ACCESS : String(current)}
                disabled={rowsDisabled || locked}
                options={accessOptions([project])}
                onChange={(value) => onSetRole(project.id, value === NO_ACCESS ? null : Number(value))}
              />
            </div>
          );
        })}
        {filtered.length === 0 ? (
          <div className="project-access-empty px-3 py-4 text-xs text-slate-400">No projects match “{query}”.</div>
        ) : null}
      </div>

      {targets.length > 0 ? (
        <div className="project-access-bulk flex items-center gap-2 rounded-xl border border-night-500/70 bg-night-800/60 px-3 py-2">
          <span className="text-xs text-slate-300">{targets.length} selected</span>
          <div className="project-access-bulk-select w-40">
            <SelectField
              appearance={appearance}
              label="Bulk role"
              hideLabel
              value={bulkRole}
              disabled={rowsDisabled}
              options={bulkOptions}
              onChange={setBulkRole}
            />
          </div>
          <button type="button" className={appearance === "admin" ? "btn btn-primary" : "aist-icon-button"} disabled={rowsDisabled || !bulkAllowed} onClick={applyBulk}>
            {appearance === "admin" ? <CheckOutlined aria-hidden /> : null}
            Apply to selected
          </button>
        </div>
      ) : null}
    </div>
  );
}
