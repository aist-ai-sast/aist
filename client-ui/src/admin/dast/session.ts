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
  provider_task_id?: string;
  integration: number;
  deleting?: boolean;
};
type Message = {
  id: string; author: string; body: string; created_at: string;
  progress?: { text: string; completed_at: number | null };
};
const FOLLOW_SCROLL_TOLERANCE_PX = 40;

export class Conversation {
  readonly chat = new DeepChat();
  readonly documentRoot = document.createElement("div");
  private view: DocumentView;
  private rendered = new Map<string, { index: number; fingerprint: string }>();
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
    this.chat.names = {
      ai: { text: "DAST Agent" }, user: { text: "You" }, research: { style: { display: "none" } },
    };
    this.chat.auxiliaryStyle = `
      .dast-research { border-left: 2px solid var(--color-border-strong); padding: 4px 12px;
        color: var(--color-text-muted); font-size: 12px; line-height: 1.6; }
      .dast-research summary { cursor: pointer; font-weight: 600; }
      .dast-research .preview { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
        overflow: hidden; margin-top: 6px; font-weight: 400; }
      .dast-research[open] .preview { display: none; }
      .dast-research pre { white-space: pre-wrap; overflow-wrap: anywhere; font: inherit; margin: 8px 0; }
      .dast-research .spinner { display: inline-block; width: 10px; height: 10px; margin-right: 6px;
        border: 2px solid var(--color-border); border-top-color: var(--color-dd-interactive-700);
        border-radius: 50%; animation: research-spin 1s linear infinite; }
      @keyframes research-spin { to { transform: rotate(360deg); } }
      @media (prefers-reduced-motion: reduce) { .dast-research .spinner { animation: none; } }
    `;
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
        research: { bubble: { backgroundColor: "transparent", padding: "0", width: "100%" } },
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
      !this.task.deleting &&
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
      .flatMap((message) => {
        const entries: MessageContent[] = [];
        if (message.progress) entries.push({
          html: this.progressHtml(message), role: "research", custom: { id: `${message.id}:progress` },
        });
        if (message.body) entries.push({
          // Disable Markdown images without permitting provider HTML or passive external requests.
          text: message.body.replace(/\\/g, "\\\\").replace(/!/g, "\\!"),
          role: ["operator", "user"].includes(message.author) ? "user" : "ai",
          custom: { id: message.id, sourceText: message.body },
        });
        return entries;
      });
  }

  private progressHtml(message: Message): string {
    const progress = message.progress!;
    const details = document.createElement("details");
    details.className = "dast-research";
    details.dataset.progress = message.id;
    const summary = document.createElement("summary");
    if (progress.completed_at === null) {
      const spinner = document.createElement("span");
      spinner.className = "spinner";
      spinner.setAttribute("aria-hidden", "true");
      summary.append(spinner);
    }
    const elapsed = Math.max(0, Math.floor(((progress.completed_at ?? Date.now() / 1000) * 1000
      - Date.parse(message.created_at)) / 1000));
    summary.append(document.createTextNode(`${progress.completed_at === null ? "Researching" : "Research progress"} · ${Math.floor(elapsed / 60)}:${String(elapsed % 60).padStart(2, "0")}`));
    const preview = document.createElement("span");
    preview.className = "preview";
    preview.textContent = progress.text.trim().split("\n").slice(-2).join("\n") || "Starting investigation…";
    if (progress.completed_at === null) summary.append(preview);
    const body = document.createElement("pre");
    body.textContent = progress.text || "No intermediate output was recorded.";
    details.append(summary, body);
    return details.outerHTML;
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
    this.supported = this.view.update(descriptor, !online || this.pending || Boolean(task.deleting));
    if (!this.ready) return;
    this.chat.disableSubmitButton(!this.canSend());
    if (this.pending) return;
    const scroll = this.chat.shadowRoot?.querySelector<HTMLElement>("#messages");
    const top = scroll?.scrollTop ?? 0;
    const atEnd = !scroll || scroll.scrollHeight - scroll.clientHeight - top < FOLLOW_SCROLL_TOLERANCE_PX;
    const expanded = new Map(Array.from(this.chat.shadowRoot?.querySelectorAll<HTMLDetailsElement>(
      "details[data-progress]",
    ) ?? []).map((node) => [node.dataset.progress, node.open]));
    const existing = this.chat.getMessages();
    for (const message of this.messageHistory()) {
      const id = message.custom.id as string;
      const fingerprint = JSON.stringify(message);
      let rendered = this.rendered.get(id);
      if (!rendered) {
        const claimed = new Set(Array.from(this.rendered.values()).map((entry) => entry.index));
        // Adopt the local user echo when the durable conversation acknowledges it.
        const index = existing.findIndex((entry, index) => !claimed.has(index) &&
          (entry.custom?.id === id || (message.role === "user" && entry.role === "user" &&
            !entry.custom?.id && entry.text === message.custom.sourceText)));
        if (index >= 0) rendered = { index, fingerprint: "" };
      }
      if (rendered) {
        if (rendered.fingerprint !== fingerprint) this.chat.updateMessage(message, rendered.index);
        this.rendered.set(id, { ...rendered, fingerprint });
      } else {
        const index = this.chat.getMessages().length;
        this.chat.addMessage(message, true);
        this.rendered.set(id, { index, fingerprint });
      }
    }
    for (const node of this.chat.shadowRoot?.querySelectorAll<HTMLDetailsElement>("details[data-progress]") ?? [])
      node.open = expanded.get(node.dataset.progress) ?? false;
    if (atEnd) this.chat.scrollToBottom();
    else if (scroll) scroll.scrollTop = top;
  }

  destroy(): void {
    this.view.destroy();
    this.chat.remove();
    this.documentRoot.remove();
  }
}
