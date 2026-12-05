import { createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { applyPatch, compare } from "fast-json-patch";
import type {
  OnboardingAction,
  OnboardingBlock,
  OnboardingDocument,
} from "../../lib/dastOnboarding";
import { unsupportedOnboardingRequirements } from "../../lib/dastOnboarding";
import { SchemaEditor } from "./forms";
import {
  AttachmentForm,
  DraftAttachments,
  type DraftAttachment,
} from "./attachment";

export type SendAction = (
  action: OnboardingAction,
  values: Record<string, unknown>,
  file?: File | File[],
) => Promise<void>;
export type ChatAction = { action: OnboardingAction; field: string };

export function chatAction(
  document: OnboardingDocument,
): ChatAction | undefined {
  const conversations = document.blocks
    .filter((block) => block.kind === "conversation")
    .map((block) => block.id);
  for (const action of document.actions) {
    if (
      !conversations.includes(action.after_block ?? "") ||
      action.collapsed ||
      action.confirmation ||
      action.transport === "file"
    )
      continue;
    const textFields = Object.entries(
      action.form_schema.properties ?? {},
    ).filter(
      ([key, schema]) =>
        schema !== null &&
        typeof schema === "object" &&
        "type" in schema &&
        schema.type === "string" &&
        action.ui_schema[key]?.["ui:widget"] === "textarea",
    );
    if (textFields.length !== 1) continue;
    const field = textFields[0][0];
    if (
      (action.form_schema.required ?? []).every((key: string) => key === field)
    )
      return { action, field };
  }
  return undefined;
}

function element<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  text?: string,
  className?: string,
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function valueNode(value: unknown): HTMLElement {
  if (Array.isArray(value)) {
    const list = element("ul");
    value.forEach((item) => {
      const row = element("li");
      row.append(valueNode(item));
      list.append(row);
    });
    return list;
  }
  if (value && typeof value === "object") {
    const list = element("dl");
    for (const [key, child] of Object.entries(value)) {
      const detail = element("dd");
      detail.append(valueNode(child));
      list.append(element("dt", key), detail);
    }
    return list;
  }
  return element(
    "p",
    value === null || value === undefined ? "" : String(value),
  );
}

function blockNode(block: OnboardingBlock, value: unknown): HTMLElement {
  const region = element("details", undefined, "dast-document-block");
  region.open = true;
  region.append(element("summary", block.title));
  if (["table", "checks"].includes(block.kind) && Array.isArray(value)) {
    for (const row of value) {
      if (!row || typeof row !== "object") continue;
      const entry = element("dl", undefined, "dast-record");
      for (const [key, label] of Object.entries(block.columns)) {
        const detail = element("dd");
        detail.append(valueNode(row[key]));
        entry.append(element("dt", label), detail);
      }
      region.append(entry);
    }
  } else region.append(valueNode(value));
  return region;
}

type FormDraft = {
  attachments: DraftAttachment[];
  baseline: Record<string, unknown>;
  values: Record<string, unknown>;
};

class ActionForm {
  readonly root: HTMLElement;
  private editor: SchemaEditor;
  private attachments: DraftAttachment[];
  private attachmentRoot?: Root;
  private confirmed = element("input");
  private submit = element("button", undefined, "btn btn-primary");
  private error = element("p", "", "text-danger");
  private pending = false;
  private baseline?: Record<string, unknown>;
  private unresolvedDraft?: FormDraft;
  private conflict = element("div");
  private destroyed = false;
  private disabled = false;
  private digest: string;
  action: OnboardingAction;
  readonly schemaKey: string;

  constructor(
    action: OnboardingAction,
    digest: string,
    send: SendAction,
    draft?: FormDraft,
  ) {
    this.action = action;
    this.attachments = draft?.attachments ?? [];
    this.digest = digest;
    this.schemaKey = ActionForm.signature(action);
    this.root = element(
      action.collapsed ? "details" : "section",
      undefined,
      "dast-action",
    );
    this.root.dataset.action = action.id;
    this.root.append(
      element(action.collapsed ? "summary" : "h5", action.label),
    );
    const form = element("form");
    form.noValidate = true;
    const host = element("div");
    form.append(host);
    host.hidden = action.input_key === "";
    this.editor = new SchemaEditor(
      host,
      action.form_schema,
      action.ui_schema,
      undefined,
      action.file_input?.field,
    );
    if (action.file_input) {
      const attachmentHost = element("div");
      form.append(attachmentHost);
      this.attachmentRoot = createRoot(attachmentHost);
    }
    void this.editor.ready.then(() => {
      if (this.destroyed) return;
      this.baseline = structuredClone(this.editor.value());
      if (draft) this.restoreDraft(draft);
      this.updateControls();
    });
    this.confirmed.type = "checkbox";
    if (action.confirmation) {
      const label = element("label", undefined, "dast-confirmation");
      label.append(
        this.confirmed,
        document.createTextNode(action.confirmation),
      );
      form.append(label);
      this.confirmed.onchange = () => this.updateControls();
    }
    this.submit.type = "submit";
    this.submit.textContent = action.label;
    this.submit.disabled = Boolean(action.confirmation);
    form.append(this.conflict, this.error, this.submit);
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (
        this.disabled ||
        this.pending ||
        this.unresolvedDraft ||
        (this.action.confirmation && !this.confirmed.checked)
      )
        return;
      await this.editor.ready;
      if (this.action.file_input)
        this.editor.setValue({
          ...this.editor.value(),
          [this.action.file_input.field]: this.attachments.map(
            (item) => item.values,
          ),
        });
      const values = this.editor.value();
      if (!this.editor.valid()) {
        this.error.textContent = this.editor.validationMessages().join(" ");
        return;
      }
      this.pending = true;
      this.submit.disabled = true;
      this.error.textContent = "";
      try {
        await send(
          this.action,
          values,
          this.action.transport === "multipart"
            ? this.attachments.map((item) => item.file)
            : undefined,
        );
        this.attachments = [];
        this.baseline = structuredClone(values);
        this.confirmed.checked = false;
      } catch (error) {
        this.error.textContent =
          error instanceof Error
            ? error.message
            : "Could not confirm delivery. Input retained.";
      } finally {
        this.pending = false;
        this.updateControls();
      }
    };
    this.root.append(form);
  }

  private restoreDraft(draft: FormDraft): void {
    try {
      this.editor.setValue(
        applyPatch(
          this.baseline!,
          compare(draft.baseline, draft.values, true),
          true,
          false,
        ).newDocument,
      );
    } catch {
      this.unresolvedDraft = draft;
      const message = element(
        "p",
        "DAST changed a field you edited. Choose which values to keep before sending.",
      );
      const latest = element(
        "button",
        "Use latest DAST values",
        "btn btn-default",
      );
      const keep = element(
        "button",
        "Keep my edited fields",
        "btn btn-default",
      );
      latest.type = keep.type = "button";
      latest.onclick = () => {
        this.editor.setValue(this.baseline!);
        this.unresolvedDraft = undefined;
        this.conflict.replaceChildren();
        this.updateControls();
      };
      keep.onclick = () => {
        try {
          this.editor.setValue(
            applyPatch(
              this.baseline!,
              compare(draft.baseline, draft.values),
              true,
              false,
            ).newDocument,
          );
          this.unresolvedDraft = undefined;
          this.conflict.replaceChildren();
          this.updateControls();
        } catch {
          message.textContent =
            "DAST removed or changed an edited field. Use the latest values and re-enter the applicable changes.";
        }
      };
      this.conflict.replaceChildren(message, latest, keep);
    }
  }

  update(action: OnboardingAction, digest: string, disabled: boolean): void {
    if (this.digest !== digest) this.confirmed.checked = false;
    this.digest = digest;
    this.action = action;
    this.disabled = disabled;
    this.updateControls();
  }
  private updateControls(): void {
    const input = this.action.file_input;
    if (this.attachmentRoot && input) {
      const schema = this.action.form_schema;
      const items = schema.properties?.[input.field]?.items;
      this.attachmentRoot.render(
        createElement(DraftAttachments, {
          action: {
            ...this.action,
            label: input.label,
            transport: "file",
            file_name_field: input.file_name_field,
            form_schema: {
              ...items,
              $defs: schema.$defs,
              definitions: schema.definitions,
            },
            ui_schema: this.action.ui_schema[input.field]?.items ?? {},
          },
          digest: this.digest,
          disabled:
            this.disabled || this.pending || Boolean(this.unresolvedDraft),
          items: this.attachments,
          onChange: (attachments) => {
            this.attachments = attachments;
            this.editor.setValue({
              ...this.editor.value(),
              [input.field]: attachments.map((item) => item.values),
            });
            this.updateControls();
          },
        }),
      );
    }
    this.submit.disabled =
      this.disabled ||
      this.pending ||
      !this.baseline ||
      Boolean(this.unresolvedDraft) ||
      Boolean(this.action.confirmation && !this.confirmed.checked);
    this.confirmed.disabled = this.disabled || this.pending;
  }
  static signature(action: OnboardingAction): string {
    return JSON.stringify([
      action.form_schema,
      action.ui_schema,
      action.transport,
      action.confirmation,
      action.label,
      action.collapsed,
      action.file_input,
    ]);
  }
  draft(): FormDraft | undefined {
    return (
      this.unresolvedDraft ??
      (this.baseline
        ? {
            baseline: this.baseline,
            attachments: this.attachments,
            values: structuredClone(this.editor.value()),
          }
        : undefined)
    );
  }
  destroy(): void {
    this.destroyed = true;
    this.attachmentRoot?.unmount();
    this.editor.destroy();
    this.root.remove();
  }
}

export class DocumentView {
  private forms = new Map<string, ActionForm | AttachmentForm>();
  private blocks = element("div");
  private actions = element("div");
  private warning = element("p", "", "alert alert-warning");
  private blockFingerprint = "";
  constructor(
    root: HTMLElement,
    private send: SendAction,
  ) {
    root.replaceChildren(this.warning, this.blocks, this.actions);
  }

  update(document: OnboardingDocument, disabled: boolean): boolean {
    const unsupported = unsupportedOnboardingRequirements(document);
    this.warning.hidden = !unsupported.length;
    this.warning.textContent = `Update AIST to use this provider document: ${unsupported.join(", ")}`;
    const blocks = document.blocks.filter(
      (block) => block.kind !== "conversation",
    );
    const fingerprint = JSON.stringify(
      blocks.map((block) => [block, document.data[block.data_key]]),
    );
    if (fingerprint !== this.blockFingerprint) {
      const opened = new Map(
        Array.from(
          this.blocks.querySelectorAll<HTMLDetailsElement>(
            "details[data-block]",
          ),
        ).map((node) => [node.dataset.block, node.open]),
      );
      this.blocks.replaceChildren(
        ...blocks.map((block) => {
          const node = blockNode(
            block,
            document.data[block.data_key],
          ) as HTMLDetailsElement;
          node.dataset.block = block.id;
          node.open = opened.get(block.id) ?? node.open;
          return node;
        }),
      );
      this.blockFingerprint = fingerprint;
    }
    const chat = unsupported.length ? undefined : chatAction(document);
    const actions = document.actions.filter(
      (action) => action.id !== chat?.action.id && action.id !== "delete",
    );
    for (const [id, form] of this.forms)
      if (!actions.some((action) => action.id === id)) {
        form.destroy();
        this.forms.delete(id);
      }
    for (const action of actions) {
      let form = this.forms.get(action.id);
      const signature = ActionForm.signature(action);
      if (
        !form ||
        (form.schemaKey !== signature &&
          !(form instanceof AttachmentForm && action.transport === "file"))
      ) {
        const draft = form?.draft();
        const opened =
          form?.root instanceof HTMLDetailsElement ? form.root.open : undefined;
        form?.destroy();
        form =
          action.transport === "file"
            ? new AttachmentForm(action, this.send, signature)
            : new ActionForm(
                action,
                document.descriptor_digest,
                this.send,
                action.confirmation ? undefined : draft,
              );
        if (opened !== undefined && form.root instanceof HTMLDetailsElement)
          form.root.open = opened;
        this.forms.set(action.id, form);
      }
      form.update(
        action,
        document.descriptor_digest,
        disabled || Boolean(unsupported.length),
      );
      if (this.actions.children[actions.indexOf(action)] !== form.root) {
        this.actions.insertBefore(
          form.root,
          this.actions.children[actions.indexOf(action)] ?? null,
        );
      }
    }
    return !unsupported.length;
  }
  openAttachment(): void {
    for (const form of this.forms.values())
      if (form.action.transport === "file") {
        if (form instanceof AttachmentForm) form.open();
        return;
      }
  }
  destroy(): void {
    this.forms.forEach((form) => form.destroy());
    this.forms.clear();
  }
}
