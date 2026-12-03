import { DeepChat } from "deep-chat";
import type { MessageContent } from "deep-chat/dist/types/messages";
import type {
  OnboardingAction,
  OnboardingDocument,
  OnboardingTask,
} from "../../lib/dastOnboarding";
import { chatAction, DocumentView, type SendAction } from "./document";

export type Task = OnboardingTask & {
  fetched_at: string | null;
  provider_revision: number | null;
  integration: number;
};
type Message = { id: string; author: string; body: string; created_at: string };

export class Conversation {
  readonly chat = new DeepChat();
  readonly documentRoot = document.createElement("div");
  private view: DocumentView;
  private fingerprint = "";
  private ready = false;
  private supported = false;
  private online = false;
  private pending = false;
  task: Task;

  constructor(
    task: Task,
    private send: (
      session: Conversation,
      action: OnboardingAction,
      values: Record<string, unknown>,
      file?: File | File[],
    ) => Promise<void>,
  ) {
    this.task = task;
    this.chat.history = this.messageHistory();
    const act: SendAction = (action, values, file) =>
      this.dispatch(action, values, file);
    this.view = new DocumentView(this.documentRoot, act);
    this.chat.chatStyle = {
      width: "100%",
      height: "100%",
      minHeight: "0",
      border: "0",
      borderRadius: "0",
      fontFamily: "inherit",
    };
    this.chat.names = { ai: { text: "DAST Agent" }, user: { text: "You" } };
    this.chat.remarkable = { html: false };
    this.chat.messageStyles = {
      default: {
        shared: { bubble: { fontSize: "14px", lineHeight: "1.7" } },
        user: {
          bubble: {
            backgroundColor: "var(--color-dd-interactive-50)",
            color: "var(--color-text)",
            borderRadius: "10px 3px 10px 10px",
          },
        },
        ai: { bubble: { backgroundColor: "transparent", color: "var(--color-text)" } },
      },
    };
    this.chat.textInput = {
      placeholder: { text: "Reply or add instructions…" },
      styles: {
        container: {
          border: "1px solid var(--color-border-strong)",
          borderRadius: "8px",
          minHeight: "76px",
          paddingBottom: "42px",
        },
        text: { fontSize: "14px", padding: "10px 12px" },
      },
    };
    this.chat.submitButtonStyles = {
      position: "inside-end", tooltip: { text: "Send message" },
      submit: {
        container: { default: { width: "32px", height: "32px", margin: "6px", color: "var(--color-dd-interactive-700)" } },
        svg: { styles: { default: { width: "20px", height: "20px" } } },
      },
    };
    this.chat.customButtons = [
      {
        position: "inside-start",
        styles: {
          button: {
            default: {
              container: { default: { width: "32px", height: "32px", margin: "6px", color: "var(--color-dd-interactive-700)" } },
              svg: {
                styles: { default: { width: "20px", height: "20px" } },
                content:
                  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-label="Attach a resource"><path d="M8 12v5a4 4 0 0 0 8 0V7a3 3 0 0 0-6 0v10a1 1 0 0 0 2 0V8"/></svg>',
              },
            },
          },
        },
        tooltip: { text: "Attach a resource" },
        onClick: () => {
          this.view.openAttachment();
          return "default";
        },
      },
    ];
    this.chat.validateInput = (text) => this.canSend() && Boolean(text?.trim());
    this.chat.connect = {
      handler: async (
        body: { messages?: Array<{ text?: string }> },
        signals,
      ) => {
        const descriptor = this.document;
        const command = descriptor && chatAction(descriptor);
        if (!command || !this.canSend()) {
          await signals.onResponse({
            error: "Refresh this conversation before sending.",
          });
          return;
        }
        try {
          const messages = body.messages ?? [];
          await this.dispatch(command.action, {
            [command.field]: messages[messages.length - 1]?.text ?? "",
          });
          await signals.onResponse([]);
        } catch {
          await signals.onResponse({
            error:
              "Delivery was not confirmed. Check the conversation status before retrying.",
          });
        }
      },
    };
    this.chat.onComponentRender = () => {
      this.ready = true;
      this.update(this.task, this.online);
    };
  }

  get document(): OnboardingDocument | undefined {
    return "descriptor_digest" in this.task.document
      ? (this.task.document as OnboardingDocument)
      : undefined;
  }

  private canSend(): boolean {
    return (
      this.online &&
      this.supported &&
      !this.pending &&
      Boolean(this.document && chatAction(this.document))
    );
  }

  private messageHistory(): MessageContent[] {
    const descriptor = this.document;
    const block = descriptor?.blocks.find(
      (item) => item.kind === "conversation",
    );
    const messages = block && descriptor ? descriptor.data[block.data_key] : [];
    if (!Array.isArray(messages)) return [];
    return (messages as Message[])
      .filter((message) => message && typeof message.body === "string")
      .map((message) => ({
        // Disable Markdown image syntax without permitting provider HTML or passive external requests.
        text: message.body.replace(/\\/g, "\\\\").replace(/!/g, "\\!"),
        role: ["operator", "user"].includes(message.author) ? "user" : "ai",
      }));
  }

  async dispatch(
    action: OnboardingAction,
    values: Record<string, unknown>,
    file?: File | File[],
  ): Promise<void> {
    if (!this.online || this.pending || !this.supported)
      throw new Error("Refresh the task before sending another command.");
    this.pending = true;
    this.update(this.task, this.online);
    try {
      await this.send(this, action, values, file);
    } finally {
      this.pending = false;
      this.update(this.task, this.online);
    }
  }

  update(task: Task, online: boolean): void {
    this.task = task;
    this.online = online;
    const descriptor = this.document;
    if (!descriptor) return;
    this.supported = this.view.update(descriptor, !online || this.pending);
    if (!this.ready) return;
    this.chat.disableSubmitButton(!this.canSend());
    const block = descriptor.blocks.find(
      (item) => item.kind === "conversation",
    );
    const messages = block ? descriptor.data[block.data_key] : [];
    if (!Array.isArray(messages) || this.pending) return;
    const fingerprint = JSON.stringify(messages);
    if (fingerprint === this.fingerprint) return;
    this.fingerprint = fingerprint;
    this.chat.clearMessages(false);
    for (const message of this.messageHistory())
      this.chat.addMessage(message, true);
  }

  destroy(): void {
    this.view.destroy();
    this.chat.remove();
    this.documentRoot.remove();
  }
}
