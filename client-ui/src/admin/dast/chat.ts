import { DeepChat } from "deep-chat";
import type { MessageContent } from "deep-chat/dist/types/messages";
import { ONBOARDING_KIND, type OnboardingAction, type OnboardingDocument } from "../../lib/dastOnboarding";

type Step = { at: number; text: string; actions: number; latest_action: string };
type Progress = { text: string; steps?: Step[]; completed_at: number | null };
type Message = { id: string; author: string; body: string; created_at: string; progress?: Progress; stopped?: boolean };
const FOLLOW_SCROLL_TOLERANCE_PX = 40;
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

/** The action a document offers there that needs nothing typed or confirmed: a button beside the reply's own. */
export function chatButton(document: OnboardingDocument): OnboardingAction | undefined {
  return offeredInChat(document).find((action) => action.input_key === "" && !action.prominent);
}

function clock(milliseconds: number): string {
  const seconds = Math.max(0, Math.floor(milliseconds / 1000));
  const minutes = Math.floor(seconds / 60);
  if (minutes >= 60) return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
  return `${minutes}:${String(seconds % 60).padStart(2, "0")}`;
}

function element(tag: string, className: string, text = ""): HTMLElement {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

/** The task's messages in deep-chat, and the reply field DAST offers for them. */
export class Conversation {
  readonly chat = new DeepChat();
  private rendered = new Map<string, { index: number; fingerprint: string }>();
  private ready = false;
  private sending = false;
  private readonly button = element("button", "dast-chat-button") as HTMLButtonElement;

  constructor(
    private document: OnboardingDocument,
    private enabled: boolean,
    private send: (action: OnboardingAction, values: Record<string, unknown>) => Promise<void>,
    attach: () => void,
  ) {
    this.chat.history = this.messageHistory();
    this.chat.chatStyle = {
      width: "100%",
      height: "100%",
      minHeight: "0",
      border: "0",
      borderRadius: "0",
      fontFamily: "inherit",
    };
    this.chat.names = {
      ai: { style: { display: "none" } }, stopped: { style: { display: "none" } }, user: { style: { display: "none" } }, research: { style: { display: "none" } },
    };
    this.chat.auxiliaryStyle = `
      .dast-research { border-left: 2px solid var(--color-border-strong); padding: 4px 12px;
        color: var(--color-text-muted); font-size: 13px; line-height: 1.6; }
      .dast-research summary { cursor: pointer; font-weight: 600; user-select: none; }
      .dast-research .preview { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
        overflow: hidden; margin-top: 6px; font-weight: 400; }
      .dast-research[open] .preview { display: none; }
      .dast-research .step { margin: 10px 0; white-space: pre-wrap; overflow-wrap: anywhere; color: var(--color-text); }
      .dast-research .actions { color: var(--color-text-muted); font-size: 12px; }
      .dast-research .spinner { display: inline-block; width: 10px; height: 10px; margin-right: 6px;
        border: 2px solid var(--color-border); border-top-color: var(--color-dd-interactive-700);
        border-radius: 50%; animation: research-spin 1s linear infinite; }
      .dast-research .square, .dast-chat-button::before { content: ""; display: inline-block; width: 10px; height: 10px;
        border-radius: 2px; background: var(--color-dd-interactive-700); }
      .dast-research .square { margin-right: 6px; }
      .dast-chat-button { position: absolute; inset-inline-end: calc(3% + 48px); inset-block-end: 24px; z-index: 1;
        display: inline-flex; align-items: center; gap: 8px; height: 32px; padding: 0 12px; cursor: pointer;
        border: 1px solid var(--color-border-strong); border-radius: 6px; background: var(--color-surface, #fff);
        color: var(--color-text); font: inherit; font-size: 13px; font-weight: 600; }
      .dast-chat-button:disabled { cursor: default; opacity: .55; }
      .dast-chat-button[hidden] { display: none; }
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
        ai: { bubble: { backgroundColor: "transparent", color: "var(--color-text)", maxWidth: "100%" } },
        stopped: {
          bubble: { backgroundColor: "var(--color-surface-3)", border: "1px solid var(--color-border-strong)", color: "var(--color-text)", maxWidth: "100%" },
        },
        research: { bubble: { backgroundColor: "transparent", padding: "0", width: "100%" } },
      },
    };
    this.chat.textInput = {
      placeholder: { text: PLACEHOLDER },
      styles: {
        container: {
          width: "94%",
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
          attach();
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
        const command = chatAction(this.document);
        if (!command || !this.canSend()) {
          await signals.onResponse({ error: "Refresh this conversation before sending." });
          return;
        }
        const delivered = await this.deliver(command.action, { [command.field]: body.messages?.slice(-1)[0]?.text ?? "" });
        await signals.onResponse(delivered ? [] : {
          error: "Delivery was not confirmed. Check the conversation status before retrying.",
        });
        this.render();
      },
    };
    this.button.type = "button";
    this.button.addEventListener("click", () => void this.press());
    this.chat.onComponentRender = () => {
      this.ready = true;
      this.chat.shadowRoot?.querySelector("#input")?.append(this.button);
      this.render();
    };
  }

  private async deliver(action: OnboardingAction, values: Record<string, unknown>): Promise<boolean> {
    this.sending = true;
    try {
      await this.send(action, values);
      return true;
    } catch {
      return false;
    } finally {
      this.sending = false;
    }
  }

  private async press(): Promise<void> {
    const action = chatButton(this.document);
    if (!action || !this.enabled || this.sending) return;
    const delivery = this.deliver(action, {});
    this.renderControls();
    // A refusal is told where every command's is, above the conversation.
    if (await delivery) this.chat.focusInput();
    this.render();
  }

  /** The reply field and its button, without the redraw that would drop what is typed there. */
  private renderControls(): void {
    this.chat.disableSubmitButton(!this.canSend());
    const action = chatButton(this.document);
    this.button.hidden = !action;
    this.button.disabled = !this.enabled || this.sending;
    if (action) this.button.textContent = action.label;
    const reply = chatAction(this.document);
    this.chat.setPlaceholderText(reply?.action.ui_schema[reply.field]["ui:placeholder"] ?? PLACEHOLDER);
  }

  private canSend(): boolean {
    return this.enabled && !this.sending && Boolean(chatAction(this.document));
  }

  private messageHistory(): MessageContent[] {
    const block = this.document.blocks.find((item) => item.kind === ONBOARDING_KIND.CONVERSATION);
    const messages = block ? this.document.data[block.data_key] : [];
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
          role: ["operator", "user"].includes(message.author) ? "user" : message.stopped ? "stopped" : "ai",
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
    if (message.stopped) summary.append(element("span", "square"));
    const started = Date.parse(message.created_at);
    const running = progress.completed_at === null;
    const steps = progress.steps ?? [];
    const last = steps[steps.length - 1];
    summary.append(document.createTextNode(`${running ? "Researching" : message.stopped ? "Stopped" : "Research progress"} · ${
      clock((running ? Date.now() : progress.completed_at! * 1000) - started)}`));
    if (running) summary.append(element("span", "preview",
      last?.latest_action || last?.text || progress.text.trim().split("\n").slice(-2).join("\n")
      || "Starting investigation…"));
    details.append(summary);
    for (const step of steps) {
      const node = element("div", "step", step.text);
      node.append(element("div", "actions", [
        clock(step.at * 1000 - started),
        step.actions ? `${step.actions} ${step.actions === 1 ? "action" : "actions"}` : "",
        step.latest_action,
      ].filter(Boolean).join(" · ")));
      details.append(node);
    }
    if (!steps.length) details.append(element("div", "step", progress.text || "No intermediate output was recorded."));
    return details.outerHTML;
  }

  update(document: OnboardingDocument, enabled: boolean): void {
    this.document = document;
    this.enabled = enabled;
    this.render();
  }

  private render(): void {
    if (!this.ready) return;
    this.renderControls();
    if (this.sending) return;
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
    this.chat.remove();
  }
}
