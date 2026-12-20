import { useDropzone } from "react-dropzone";

import { dastBindingLabel } from "../lib/dast";
import type { DastLaunchOption } from "../lib/queries";
import type { Project } from "../types";
import SelectField from "./SelectField";

export function ImportUploadIcon({ className = "h-4 w-4" }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" className={className} fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 15V4M12 4 8 8M12 4l4 4" />
      <path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3" />
    </svg>
  );
}

type Props = {
  projects: Project[];
  projectId: string;
  onProjectChange: (value: string) => void;
  bindings: DastLaunchOption[];
  bindingId: string;
  onBindingChange: (value: string) => void;
  loading: boolean;
  failed: boolean;
  disabled: boolean;
  validating: boolean;
  onFile: (file: File) => Promise<void>;
};

export default function ImportPipelineUpload(props: Props) {
  const { getRootProps, getInputProps, isDragActive } = useDropzone({
    onDrop: (files) => { if (files[0]) void props.onFile(files[0]); },
    disabled: props.disabled,
    multiple: false,
    noKeyboard: false,
  });
  return (
    <>
      <SelectField label="Target project" value={props.projectId} onChange={props.onProjectChange}
        options={props.projects.map((project) => ({ value: String(project.id), label: project.name }))}
        placeholder="Select the project this report applies to" searchable searchPlaceholder="Search projects…" />
      <SelectField label="DAST target" value={props.bindingId} onChange={props.onBindingChange}
        options={props.bindings.map((binding) => ({ value: String(binding.id), label: dastBindingLabel(binding) }))}
        searchable searchPlaceholder="Search DAST targets…"
        placeholder={props.loading ? "Loading DAST targets…" : "Select the bound DAST target"}
        disabled={!props.projectId || props.loading || props.bindings.length === 0} />
      {props.projectId && !props.loading && !props.failed && props.bindings.length === 0 ? (
        <p className="text-xs text-amber-300">
          This project has no available DAST target. Ask a platform administrator to prepare one before importing.
        </p>
      ) : null}
      <div {...getRootProps({ role: "button", "aria-disabled": props.disabled })}
        className={[
          "flex flex-col items-center justify-center gap-2 rounded-xl border border-dashed px-6 py-10 text-sm transition outline-none",
          props.disabled ? "cursor-not-allowed border-night-500 bg-night-800 text-slate-500"
            : isDragActive ? "cursor-pointer border-brand-600 bg-brand-500/10 text-slate-100"
              : "cursor-pointer border-night-500 bg-night-800 text-slate-400 hover:border-brand-600 hover:text-slate-200",
        ].join(" ")}>
        <input {...getInputProps()} />
        <ImportUploadIcon className="h-5 w-5" />
        <span>{props.validating ? "Validating…" : isDragActive ? "Drop to upload" : "Drop a report file here, or click to browse"}</span>
      </div>
    </>
  );
}
