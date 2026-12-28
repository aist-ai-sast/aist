import { useMemo } from "react";
import { readConversation } from "../../lib/agentConversation";
import { ONBOARDING_KIND, type OnboardingAction, type OnboardingDocument } from "../../lib/dastOnboarding";
import { AgentChat } from "./AgentChat";
import type { SendAction } from "./delivery";

const PLACEHOLDER = "Reply or add instructions…";

/** What a document offers inside its conversation, in its order. */
function offeredInChat(document: OnboardingDocument): OnboardingAction[] {
  const conversations = document.blocks.filter((block) => block.kind === ONBOARDING_KIND.CONVERSATION).map((block) => block.id);
  return document.actions.filter((action) => conversations.includes(action.after_block ?? "") && !action.collapsed
    && !action.confirmation && action.transport !== "file");
}

/** The one plain text field a document offers after its conversation. */
export function chatAction(document: OnboardingDocument): { action: OnboardingAction; field: string } | undefined {
  for (const action of offeredInChat(document)) {
    const fields = Object.entries(action.form_schema.properties ?? {}).filter(([key, schema]) =>
      schema !== null && typeof schema === "object" && "type" in schema && schema.type === "string" && action.ui_schema[key]?.["ui:widget"] === "textarea");
    if (fields.length === 1 && (action.form_schema.required ?? []).every((key: string) => key === fields[0][0]))
      return { action, field: fields[0][0] };
  }
  return undefined;
}

/** The first action a document offers there that needs nothing typed or confirmed: the button of the activity line. */
export function chatButton(document: OnboardingDocument): OnboardingAction | undefined {
  return offeredInChat(document).find((action) => action.input_key === "" && !action.prominent);
}

/** The chat of an onboarding document: its messages, and the commands it offers there. */
export function Chat({ document, now, enabled, send, attach }: {
  document: OnboardingDocument;
  now: number;
  enabled: boolean;
  send: SendAction;
  attach?: () => void;
}) {
  const reply = chatAction(document);
  const stop = chatButton(document);
  const conversation = useMemo(() => {
    const block = document.blocks.find((item) => item.kind === ONBOARDING_KIND.CONVERSATION);
    return readConversation(block && document.data[block.data_key], document.data.activity, chatButton(document) !== undefined);
  }, [document]);
  const accepted = (...command: Parameters<SendAction>) => send(...command).then(() => true, () => false);

  return (
    <AgentChat agent="DAST" conversation={conversation} status={document.status ?? ""} now={now} enabled={enabled} attach={attach}
      placeholder={reply?.action.ui_schema[reply.field]["ui:placeholder"] ?? PLACEHOLDER}
      reply={reply && ((body) => accepted(reply.action, { [reply.field]: body }))}
      stop={stop && { label: stop.label, press: () => accepted(stop, {}) }} />
  );
}
