import { useCallback, useEffect, useRef, useState } from "react";

import { toUserMessage } from "../lib/api";
import { useImportPipeline, useValidateImportPipeline, type ImportPipelinePreview } from "../lib/mutations";
import { isPipelineComplete, usePipelineStatus } from "../lib/queries";
import { useToast } from "./ToastProvider";

type ImportState =
  | { step: "upload" }
  | { step: "valid"; file: File; preview: ImportPipelinePreview }
  | { step: "invalid"; file: File; problem: string }
  | { step: "progress"; pipelineId: string };

type ImportTarget = {
  projectId: number;
  bindingId: number;
  ready: boolean;
  requiresSourceRepository: boolean;
};

const SCAN_TYPE = "DAST Autonomous Scan";

/** Validation belongs to the current selection; resetting it discards any late response. */
export function usePipelineImport(target: ImportTarget, onComplete: () => void) {
  const [state, setState] = useState<ImportState>({ step: "upload" });
  const generation = useRef(0);
  const validation = useValidateImportPipeline();
  const creation = useImportPipeline();
  const statusQuery = usePipelineStatus(state.step === "progress" ? state.pipelineId : null);
  const toast = useToast();
  const status = statusQuery.data?.status;
  const finished = isPipelineComplete(statusQuery.data);
  const canSubmit = state.step === "valid" && target.ready && !creation.isPending
    && (!target.requiresSourceRepository || Boolean(state.preview.actual_source_commit));

  const reset = useCallback(() => {
    generation.current += 1;
    setState({ step: "upload" });
  }, []);

  useEffect(() => {
    if (state.step !== "progress" || !finished) return;
    toast.push(
      status === "FINISHED_WITH_WARNINGS" ? "Report imported with warnings." : "Report imported.",
      status === "FINISHED_WITH_WARNINGS" ? "info" : "success",
    );
    reset();
    onComplete();
  }, [state.step, finished, status, toast, reset, onComplete]);

  async function validate(file: File) {
    const current = ++generation.current;
    if (!target.ready) {
      setState({ step: "invalid", file, problem: "Select a target project and DAST target before choosing a file." });
      return;
    }
    try {
      const preview = await validation.mutateAsync({ file, projectId: target.projectId, bindingId: target.bindingId, scanType: SCAN_TYPE });
      if (current === generation.current) setState({ step: "valid", file, preview });
    } catch (error) {
      if (current === generation.current) setState({ step: "invalid", file, problem: toUserMessage(error) });
    }
  }

  async function submit() {
    if (!canSubmit || state.step !== "valid") return;
    try {
      const result = await creation.mutateAsync({ file: state.file, projectId: target.projectId, bindingId: target.bindingId, scanType: SCAN_TYPE });
      setState({ step: "progress", pipelineId: result.pipeline_id });
    } catch (error) {
      setState({ step: "invalid", file: state.file, problem: toUserMessage(error) });
    }
  }

  return { state, status, reset, validate, submit, canSubmit, validating: validation.isPending, submitting: creation.isPending };
}
