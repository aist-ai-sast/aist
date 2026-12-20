import { useCallback, useId, useMemo, useState } from "react";
import * as Select from "@radix-ui/react-select";
import { Command } from "cmdk";
import { Select as AdminSelect } from "antd";

import TagComboboxPopover from "./TagComboboxPopover";

type Option = {
  value: string;
  label: string;
  disabled?: boolean;
};

/** Long lists offer search by default; callers can explicitly choose either presentation. */
export const SEARCHABLE_OPTION_THRESHOLD = 12;

const TRIGGER_CLASS =
  "flex h-10 w-full items-center justify-between gap-2 rounded-xl border border-night-500 bg-night-600 px-3 text-left text-sm text-white outline-none transition focus-visible:border-brand-600 focus-visible:ring-2 focus-visible:ring-brand-600/60 data-[state=open]:border-brand-600 data-[state=open]:ring-2 data-[state=open]:ring-brand-600/60";

type SelectFieldProps = {
  appearance?: "portal" | "admin";
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: Option[];
  disabled?: boolean;
  placeholder?: string;
  hideLabel?: boolean;
  showIndicator?: boolean;
  side?: "top" | "bottom" | "left" | "right";
  clearable?: boolean;
  clearLabel?: string;
  /** Defaults to on once the list passes `SEARCHABLE_OPTION_THRESHOLD`. */
  searchable?: boolean;
  searchPlaceholder?: string;
};

function ChevronIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 20 20" fill="currentColor" className="shrink-0 text-slate-400" aria-hidden="true">
      <path d="M5.25 7.5 10 12.25 14.75 7.5H5.25Z" />
    </svg>
  );
}

/**
 * Searchable variant: Radix Popover owns positioning, dismissal and focus, cmdk owns
 * filtering, keyboard navigation and the empty state — the same pair, and the same visual
 * grammar, as `TagFilter`. This component only maps between option values and the trigger.
 */
function SearchableSelect({
  label,
  value,
  onChange,
  options,
  disabled,
  placeholder,
  labelId,
  hideLabel,
  side,
  searchPlaceholder,
}: Required<Pick<SelectFieldProps, "label" | "value" | "onChange" | "options" | "placeholder">> &
  Pick<SelectFieldProps, "disabled" | "hideLabel" | "side" | "searchPlaceholder"> & { labelId: string }) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");

  const selected = useMemo(() => options.find((option) => option.value === value), [options, value]);

  // Encode identity separately from the case-insensitive label search.
  const labelByValue = useMemo(() => {
    return new Map(options.map((option) => [JSON.stringify(option.value), option.label]));
  }, [options]);

  const filterOption = useCallback(
    (itemValue: string, search: string) => {
      const needle = search.trim().toLowerCase();
      if (!needle) return 1;
      const label = labelByValue.get(itemValue) ?? itemValue;
      return label.toLowerCase().includes(needle) ? 1 : 0;
    },
    [labelByValue],
  );

  function close() {
    setOpen(false);
    setQuery("");
  }

  function pick(next: string) {
    onChange(next);
    close();
  }

  return (
    <TagComboboxPopover
      label={label} open={open} onOpenChange={(next) => (next ? setOpen(true) : close())}
      query={query} onQueryChange={setQuery} filter={filterOption} side={side}
      searchPlaceholder={searchPlaceholder ?? `Search ${label.toLowerCase()}…`}
      contentClassName="w-[var(--radix-popover-trigger-width)] min-w-[220px] max-w-[calc(100vw-2rem)]"
      trigger={<button
        type="button"
        aria-labelledby={hideLabel ? undefined : labelId}
        aria-label={hideLabel ? label : undefined}
        disabled={disabled}
        className={[TRIGGER_CLASS, hideLabel ? "mt-0" : "mt-2", disabled ? "opacity-60" : ""].join(" ")}
      >
        <span className={["min-w-0 flex-1 truncate", selected ? "text-white" : "text-slate-400"].join(" ")}>
          {selected?.label ?? placeholder}
        </span>
        <ChevronIcon />
      </button>}
    >
              <Command.Empty className="px-3 py-4 text-center text-xs text-slate-500">
                No match for “{query}”
              </Command.Empty>
              {options.map((option) => (
                <Command.Item
                  key={option.value}
                  value={JSON.stringify(option.value)}
                  disabled={option.disabled}
                  // The guard is ours rather than cmdk's: a disabled option must not be
                  // selectable regardless of how the list library treats `disabled`.
                  onSelect={() => {
                    if (option.disabled) return;
                    pick(option.value);
                  }}
                  className="flex cursor-pointer select-none items-center gap-2 rounded-lg px-3 py-2 text-sm text-slate-200 outline-none data-[selected=true]:bg-night-700 data-[disabled=true]:text-slate-500"
                >
                  <span className="w-3.5 shrink-0 text-brand-500" aria-hidden="true">
                    {option.value === value ? "✓" : ""}
                  </span>
                  <span className="min-w-0 flex-1 truncate">{option.label}</span>
                </Command.Item>
              ))}
    </TagComboboxPopover>
  );
}

export default function SelectField({
  appearance = "portal",
  label,
  value,
  onChange,
  options,
  disabled,
  placeholder = "Select",
  hideLabel = false,
  showIndicator = true,
  side,
  clearable = false,
  clearLabel = "None",
  searchable,
  searchPlaceholder,
}: SelectFieldProps) {
  const labelId = useId();
  const withSearch = searchable ?? options.length >= SEARCHABLE_OPTION_THRESHOLD;
  const choices = clearable && !options.some((option) => option.value === "")
    ? [{ value: "", label: clearLabel }, ...options] : options;

  if (appearance === "admin") {
    return (
      <div className="aist-admin-select">
        {hideLabel ? null : <label htmlFor={labelId}>{label}</label>}
        <AdminSelect
          id={labelId}
          aria-label={label}
          value={choices.some((option) => option.value === value) ? value : undefined}
          onChange={onChange}
          options={choices}
          disabled={disabled}
          placeholder={placeholder}
          showSearch={withSearch}
          optionFilterProp="label"
          virtual={false}
          style={{ width: "100%" }}
        />
      </div>
    );
  }

  // JSON encoding keeps provider values distinct from Radix's reserved empty selection.
  function handleChange(v: string) {
    onChange(JSON.parse(v));
  }

  return (
    <div>
      {hideLabel ? null : <span id={labelId} className="text-xs text-slate-400">{label}</span>}
      {withSearch ? (
        <SearchableSelect
          label={label}
          labelId={labelId}
          value={value}
          onChange={onChange}
          options={choices}
          disabled={disabled}
          placeholder={placeholder}
          hideLabel={hideLabel}
          side={side}
          searchPlaceholder={searchPlaceholder}
        />
      ) : (
        <Select.Root value={choices.some((option) => option.value === value) ? JSON.stringify(value) : ""}
          onValueChange={handleChange} disabled={disabled}>
          <Select.Trigger
            aria-labelledby={hideLabel ? undefined : labelId}
            aria-label={hideLabel ? label : undefined}
            className={[TRIGGER_CLASS, hideLabel ? "mt-0" : "mt-2"].join(" ")}
          >
            <Select.Value className="min-w-0 truncate" placeholder={placeholder} />
            {showIndicator ? (
              <Select.Icon className="text-slate-400">
                <ChevronIcon />
              </Select.Icon>
            ) : null}
          </Select.Trigger>
          <Select.Portal>
            <Select.Content
              position="popper"
              side={side}
              className="z-[100] max-w-[var(--radix-select-content-available-width)] overflow-hidden rounded-xl border border-night-500 bg-night-900 shadow-panel"
              style={{ minWidth: "var(--radix-select-trigger-width)" }}
            >
              <Select.Viewport className="p-1">
                {choices.map((option) => (
                  <Select.Item
                    key={option.value}
                    value={JSON.stringify(option.value)}
                    disabled={option.disabled}
                    className="cursor-pointer select-none rounded-lg px-3 py-2 text-sm text-slate-200 outline-none data-[highlighted]:bg-night-700 data-[state=checked]:bg-night-600 data-[disabled]:text-slate-500"
                  >
                    <Select.ItemText>{option.label}</Select.ItemText>
                  </Select.Item>
                ))}
              </Select.Viewport>
            </Select.Content>
          </Select.Portal>
        </Select.Root>
      )}
    </div>
  );
}
