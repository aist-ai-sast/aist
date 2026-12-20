import { useState } from "react";

import { useProjectDastBindings, useProjects } from "../lib/queries";
import ImportPipelinePreview from "./ImportPipelinePreview";
import ImportPipelineUpload from "./ImportPipelineUpload";
import Modal from "./Modal";
import PageErrorState from "./PageErrorState";
import PermissionGate from "./PermissionGate";
import { usePipelineImport } from "./usePipelineImport";

export { ImportUploadIcon } from "./ImportPipelineUpload";

export default function ImportPipelineDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [projectId, setProjectId] = useState("");
  const [bindingId, setBindingId] = useState("");
  const { data: projects = [] } = useProjects();
  const operableProjects = projects.filter((project) => project.allowedActions.includes("project_operate"));
  const canOperate = operableProjects.some((project) => String(project.id) === projectId);
  const bindings = useProjectDastBindings(projectId ? Number(projectId) : undefined);
  const selectedBinding = bindings.data?.find((binding) => String(binding.id) === bindingId);
  const requiresSourceRepository = selectedBinding?.requires_source_repository ?? true;
  const targetProblem = !canOperate
    ? "You no longer have permission to import into this project. Choose an available project."
    : bindings.isLoading
      ? "Loading DAST targets…"
      : !selectedBinding
        ? "The selected DAST target is no longer available. Choose a target and validate the report again."
        : null;
  const targetReady = targetProblem === null && !bindings.isError;
  const flow = usePipelineImport({
    projectId: Number(projectId), bindingId: Number(bindingId), ready: targetReady, requiresSourceRepository,
  }, finish);
  const { state } = flow;

  function finish() {
    setProjectId("");
    setBindingId("");
    onClose();
  }

  function changeProject(value: string) {
    flow.reset();
    setProjectId(value);
    setBindingId("");
  }

  function changeBinding(value: string) {
    flow.reset();
    setBindingId(value);
  }

  function close() {
    if (state.step === "progress" || flow.submitting) return;
    flow.reset();
    finish();
  }

  return (
    <Modal open={open} onClose={close} title="Import report">
      <div className="flex flex-col gap-4">
        <h2 className="text-base font-semibold text-white">Import report</h2>
        {projectId && state.step !== "progress" && bindings.isError ? (
          <div role="alert">
            <PageErrorState error={bindings.error} fallbackTitle="Could not load DAST targets" />
            <button type="button" className="text-xs text-brand-500" onClick={() => void bindings.refetch()}>
              Retry loading targets
            </button>
          </div>
        ) : null}
        {state.step === "valid" && !bindings.isError && targetProblem ? (
          <div role="alert" className="space-y-2 text-xs text-amber-300">
            <p>{targetProblem}</p>
            {!bindings.isLoading ? (
              <button type="button" className="text-brand-500" onClick={() => changeBinding("")}>Choose another target</button>
            ) : null}
          </div>
        ) : null}
        {state.step === "upload" ? (
          <ImportPipelineUpload projects={operableProjects} projectId={projectId} onProjectChange={changeProject}
            bindings={bindings.data ?? []} bindingId={bindingId} onBindingChange={changeBinding}
            loading={bindings.isLoading} failed={bindings.isError} disabled={!targetReady || flow.validating}
            validating={flow.validating} onFile={flow.validate} />
        ) : null}
        {state.step === "valid" || state.step === "invalid" ? (
          <div className="text-xs text-slate-400">File: <span className="text-slate-200">{state.file.name}</span></div>
        ) : null}
        {state.step === "invalid" ? (
          <>
            <div className="rounded-xl border border-danger-500/40 bg-danger-500/10 p-3 text-sm text-danger-100">
              <p className="font-medium">This report can&apos;t be imported:</p>
              <p className="mt-1">{state.problem}</p>
            </div>
            <div className="flex justify-end">
              <button type="button" className="rounded-xl border border-night-500 px-4 py-2 text-sm text-slate-300 hover:bg-night-600" onClick={close}>Close</button>
            </div>
          </>
        ) : null}
        {state.step === "valid" ? (
          <>
            <ImportPipelinePreview preview={state.preview} requiresSourceRepository={requiresSourceRepository} />
            <div className="flex justify-end gap-2">
              <button type="button" disabled={flow.submitting} onClick={close}
                className="rounded-xl border border-night-500 px-4 py-2 text-sm text-slate-300 hover:bg-night-600">Cancel</button>
              <PermissionGate action="project_operate" decision={canOperate}>
                <button type="button" disabled={!flow.canSubmit} onClick={flow.submit}
                  className="rounded-xl bg-brand-600 px-4 py-2 text-sm font-medium text-night-900 transition disabled:cursor-not-allowed disabled:opacity-50 hover:bg-brand-500">
                  {flow.submitting ? "Creating pipeline…" : "Create pipeline"}
                </button>
              </PermissionGate>
            </div>
          </>
        ) : null}
        {state.step === "progress" ? (
          <div className="flex flex-col gap-3">
            <div className="h-2 w-full overflow-hidden rounded-full bg-night-800">
              <div className="h-full w-1/3 animate-pulse rounded-full bg-brand-600 motion-reduce:animate-none" />
            </div>
            <p className="text-sm text-slate-300">Importing report… ({flow.status ?? "starting"})</p>
          </div>
        ) : null}
      </div>
    </Modal>
  );
}
