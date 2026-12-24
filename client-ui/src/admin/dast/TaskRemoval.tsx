import { DeleteOutlined } from "@ant-design/icons";
import { useMutation } from "@tanstack/react-query";
import { Alert, Button, Spin } from "antd";
import { useState } from "react";
import { fetchJson, toUserMessage } from "../../lib/api";
import {
  DELETE_ACTION, type OnboardingAction, type OnboardingDocument, type OnboardingSummary, type OnboardingTask,
} from "../../lib/dastOnboarding";
import type { SendAction } from "./delivery";
import { InnerModal } from "./InnerModal";

/** A task DAST never received has no provider action; AIST deletes it itself. */
const UNSENT: OnboardingAction = {
  id: DELETE_ACTION, method: "DELETE", href: "", label: "Delete onboarding task", input_key: "", form_schema: {}, ui_schema: {},
  confirmation: "This deletes the onboarding task and its unsent input.",
};

export function TaskRemoval({ task, title, url, disabled, send }: {
  task: OnboardingSummary;
  title: string;
  url: string;
  disabled: boolean;
  send: (taskId: string, document: OnboardingDocument | undefined, ...command: Parameters<SendAction>) => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  /** Deletion as DAST offers it now. */
  const read = async () => {
    const { document } = await fetchJson<OnboardingTask>(url);
    const current = "descriptor_digest" in document ? document as OnboardingDocument : undefined;
    const action = current?.actions.find((item) => item.id === DELETE_ACTION);
    if (task.provider_task_id && !action) throw new Error("DAST does not offer deletion of this task now.");
    return action ? { document: current, action } : { document: undefined, action: UNSENT };
  };
  const offer = useMutation({ mutationFn: read });
  const remove = useMutation({
    // Read again: the task may have moved on while the operator was deciding.
    mutationFn: read,
    onSuccess: ({ document, action }) => {
      setOpen(false);
      // A refusal is reported with the other deliveries.
      send(task.id, document, action, {}).catch(() => undefined);
    },
  });
  const failure = remove.error ?? offer.error;
  const show = () => {
    remove.reset();
    offer.mutate();
    setOpen(true);
  };
  return (
    <>
      <Button type="text" size="small" danger icon={<DeleteOutlined />} title="Delete onboarding task"
        aria-label={`Delete onboarding task: ${title}`} disabled={disabled} onClick={show} />
      <InnerModal
        open={open}
        width={480}
        title="Delete onboarding task?"
        okText={offer.data?.action.label ?? UNSENT.label}
        cancelText="Keep task"
        okButtonProps={{ danger: true, disabled: !offer.data, loading: remove.isPending }}
        cancelButtonProps={{ autoFocus: true }}
        onDismiss={() => setOpen(false)}
        onOk={() => remove.mutate()}
      >
        {offer.isPending && <Spin />}
        {offer.data && <p>{offer.data.action.confirmation}</p>}
        {failure && <Alert type="error" showIcon message={toUserMessage(failure)} />}
      </InnerModal>
    </>
  );
}
