import { createRoot, type Root } from "react-dom/client";
import { useState } from "react";

import SelectField from "../../components/SelectField";
import { AdminTheme } from "../shared/AdminTheme";
import "./style.css";

declare global { interface Window { aistEnhanceSelect: (select: HTMLSelectElement | null) => void } }

const roots = new WeakMap<HTMLSelectElement, { root: Root; revision: number }>();

function DressedSelect({ select }: { select: HTMLSelectElement }) {
  const [, redraw] = useState(0);
  const label = select.labels?.[0]?.textContent?.trim() || select.closest(".row, .mb-2")?.querySelector("label")?.textContent?.trim() || select.name;
  const options = [...select.options]
    .filter((option) => option.value || !select.required)
    .map((option) => ({ value: option.value, label: /^-+$/.test(option.text.trim()) ? "None" : option.text.trim(), disabled: option.disabled }));
  return <SelectField appearance="admin" hideLabel label={label} value={select.value} options={options} disabled={select.disabled}
    searchable={options.length > 5} placeholder={`Select ${label.toLowerCase()}`}
    onChange={(value) => { select.value = value; select.dispatchEvent(new Event("change", { bubbles: true })); redraw((now) => now + 1); }} />;
}

/** Shows a form's own select as the shared SelectField; the select keeps the value, its validation and its scripts. */
window.aistEnhanceSelect = (select) => {
  if (!select) return;
  let mounted = roots.get(select);
  if (!mounted) {
    const host = document.createElement("div");
    host.className = "aist-dressed-select";
    select.before(host);
    host.append(select);
    const target = document.createElement("div");
    host.append(target);
    select.tabIndex = -1;
    mounted = { root: createRoot(target), revision: 0 };
    roots.set(select, mounted);
  }
  mounted.revision += 1;
  mounted.root.render(<AdminTheme><DressedSelect key={mounted.revision} select={select} /></AdminTheme>);
};

document.addEventListener("DOMContentLoaded", () => window.setTimeout(() =>
  document.querySelectorAll<HTMLSelectElement>("select[required]").forEach((select) => window.aistEnhanceSelect(select)), 0));
