import {
  ApiError,
  fetchJson,
  postFormData,
  toUserMessage,
} from "../../lib/api";
import type {
  OnboardingAction,
  OnboardingDecision,
  OnboardingReceipt,
} from "../../lib/dastOnboarding";
import { Bindings } from "./bindings";
import { Conversation, type Task } from "./session";
import { Modal } from "antd";
import { createElement } from "react";
import { createRoot } from "react-dom/client";
import { AdminTheme } from "../shared/AdminTheme";
import "./style.css";

declare global {
  interface Window {
    aistEnhanceSelect(select: HTMLSelectElement): void;
    htmx: {
      process(element: HTMLElement): void;
      trigger(element: HTMLElement, event: string): void;
      remove(element: HTMLElement): void;
    };
  }
}
type Project = { projectId: number; organizationId: number; name: string };
type Integration = {
  id: number;
  name: string;
  integration_type: string;
  is_active: boolean;
};
type HtmxEvent = CustomEvent<{
  elt: HTMLElement;
  xhr: XMLHttpRequest;
  successful?: boolean;
}>;
type Pending = {
  session: Conversation;
  decision: OnboardingDecision;
  file?: File | File[];
  poll: HTMLElement;
  resolve: () => void;
  reject: (error: Error) => void;
  sending: boolean;
  retry: boolean;
};

const TASK_PLACEHOLDER = "00000000-0000-0000-0000-000000000001";
const REQUEST_PLACEHOLDER = "00000000-0000-0000-0000-000000000002";

export class ProjectDast {
  private project?: Project;
  private generation = 0;
  private sessions = new Map<string, Conversation>();
  private listed = new Set<string>();
  private selected?: Conversation;
  private pending = new Map<string, Pending>();
  private bindings?: Bindings;
  private online = false;
  private createId: string | null = null;
  private creating = false;
  private bindingFingerprint = "";
  private receiptTemplate: HTMLElement;
  private poll: HTMLElement;
  private select: HTMLSelectElement;

  constructor(
    private root: HTMLElement,
    private modal: HTMLDialogElement,
  ) {
    this.poll = this.node("poll");
    this.receiptTemplate = this.node("receipt");
    this.select = this.node<HTMLSelectElement>("instance");
    modal.addEventListener("aist:project-open", (event) => {
      void this.open((event as CustomEvent<Project>).detail);
    });
    modal
      .querySelectorAll<HTMLButtonElement>("[data-project-tab]")
      .forEach((button) => {
        button.onclick = () => this.tab(button.dataset.projectTab === "dast");
      });
    root
      .querySelectorAll<HTMLButtonElement>('[data-dast="close"]')
      .forEach((button) => {
        button.onclick = () => modal.close();
      });
    this.node<HTMLButtonElement>("create").onclick = () => {
      void this.create();
    };
    this.node<HTMLButtonElement>("bindings-button").onclick = () => {
      this.node("conversation").hidden = true;
      this.node("bindings").hidden = false;
      void this.bindings?.refresh();
    };
    this.node<HTMLButtonElement>("add-binding").onclick = () => {
      void this.bindings?.edit();
    };
    document.addEventListener("htmx:afterRequest", (event) =>
      this.received(event as HtmxEvent),
    );
    document.addEventListener("htmx:sendError", (event) =>
      this.received(event as HtmxEvent),
    );
    modal.addEventListener("close", () => {
      this.online = false;
      this.sessions.forEach((session) => session.update(session.task, false));
    });
  }

  private node<T extends HTMLElement = HTMLElement>(name: string): T {
    const node = this.root.querySelector<T>(`[data-dast="${name}"]`);
    if (!node) throw new Error(`Missing admin DAST element: ${name}`);
    return node;
  }
  private route(name: string, id?: number): string {
    const value = this.root.dataset[name];
    if (!value) throw new Error(`Missing admin route: ${name}`);
    return id === undefined ? value : value.replace("/0/", `/${id}/`);
  }
  private taskUrl(task: string): string {
    return this.route("taskUrl").replace(
      TASK_PLACEHOLDER,
      encodeURIComponent(task),
    );
  }
  private error(message: string): void {
    this.node("error").textContent = message;
    this.node("error").hidden = !message;
  }
  private refresh(): void {
    if (this.project) window.htmx.trigger(this.poll, "dast-refresh");
  }

  private tab(dast: boolean): void {
    this.root.hidden = !dast;
    const general = this.modal.querySelector<HTMLElement>(
      "#aist-project-edit-form",
    );
    if (general) general.hidden = dast;
    this.modal.classList.toggle("dast-editor-open", dast);
    this.modal
      .querySelectorAll<HTMLButtonElement>("[data-project-tab]")
      .forEach((button) => {
        const active = (button.dataset.projectTab === "dast") === dast;
        button.classList.toggle("active", active);
        button.setAttribute("aria-pressed", String(active));
      });
    if (dast) {
      this.refresh();
      this.pending.forEach((operation) =>
        window.htmx.trigger(operation.poll, "dast-receipt"),
      );
    }
  }

  private async open(project: Project): Promise<void> {
    this.tab(false);
    if (this.project?.projectId === project.projectId) return;
    const generation = ++this.generation;
    this.pending.forEach((operation) => {
      window.htmx.remove(operation.poll);
      operation.reject(
        new Error("Conversation closed; delivery continues in the background."),
      );
    });
    this.pending.clear();
    this.deliveryStatus();
    this.sessions.forEach((session) => session.destroy());
    this.sessions.clear();
    this.listed.clear();
    this.selected = undefined;
    this.bindings?.destroy();
    this.project = project;
    this.createId = null;
    this.creating = false;
    this.bindingFingerprint = "";
    this.online = false;
    this.node("chat-host").replaceChildren();
    this.node("project-name").textContent = project.name;
    this.node("document").replaceChildren();
    this.node("sessions").replaceChildren();
    this.node("bindings").hidden = true;
    this.node("conversation").hidden = false;
    this.display();
    this.select.replaceChildren();
    this.error("");
    this.node<HTMLButtonElement>("create").disabled = true;
    this.poll.setAttribute(
      "hx-get",
      this.route("projectUrl", project.projectId),
    );
    window.htmx.process(this.poll);
    if (!project.organizationId) {
      this.error(
        "Assign this project to an organization before configuring DAST.",
      );
      return;
    }
    this.bindings = new Bindings(
      this.node("binding-list"),
      this.node("binding-editor"),
      this.route("bindingsUrl", project.projectId),
      this.route("catalogUrl", project.organizationId),
      this.route("bindingDetailUrl"),
      (message) => this.error(message),
    );
    try {
      const payload = await fetchJson<
        Integration[] | { results: Integration[] }
      >(this.route("integrationsUrl", project.organizationId));
      if (generation !== this.generation) return;
      const integrations = (
        Array.isArray(payload) ? payload : payload.results
      ).filter((item) => item.integration_type === "DAST" && item.is_active);
      integrations.forEach((item) =>
        this.select.add(new Option(item.name, String(item.id))),
      );
      window.aistEnhanceSelect(this.select);
      this.node<HTMLButtonElement>("create").disabled = !integrations.length;
      if (!integrations.length)
        this.error(
          "Configure an active DAST integration for this organization first.",
        );
    } catch (failure) {
      if (generation === this.generation) this.error(toUserMessage(failure));
    }
  }

  private async create(): Promise<void> {
    if (!this.project || !this.select.value || this.creating) return;
    const generation = this.generation;
    this.creating = true;
    this.node<HTMLButtonElement>("create").disabled = true;
    this.createId ??= crypto.randomUUID();
    try {
      const task = await fetchJson<Task>(
        this.route("projectUrl", this.project.projectId),
        {
          method: "POST",
          body: JSON.stringify({
            id: this.createId,
            integration_id: Number(this.select.value),
          }),
        },
      );
      if (generation !== this.generation) return;
      this.createId = null;
      const session = this.session(task);
      this.selectSession(session);
      this.refresh();
    } catch (failure) {
      if (generation === this.generation) this.error(toUserMessage(failure));
    } finally {
      if (generation === this.generation) {
        this.creating = false;
        this.node<HTMLButtonElement>("create").disabled = !this.select.value;
      }
    }
  }

  private session(task: Task): Conversation {
    let session = this.sessions.get(task.id);
    if (!session) {
      session = new Conversation(task, (conversation, action, values, file) =>
        this.send(conversation, action, values, file),
      );
      this.sessions.set(task.id, session);
    }
    return session;
  }

  private selectSession(session: Conversation): void {
    this.selected = session;
    this.node("bindings").hidden = true;
    this.node("conversation").hidden = false;
    const host = this.node("chat-host");
    if (host.firstElementChild !== session.chat)
      host.replaceChildren(session.chat);
    this.node("document").replaceChildren(session.documentRoot);
    this.display();
  }

  private display(): void {
    const session = this.selected;
    this.node("sessions").replaceChildren(
      ...Array.from(this.sessions.values()).map((item) => {
        const card = document.createElement("div");
        card.className = `dast-session${item === session ? " active" : ""}`;
        const button = document.createElement("button");
        button.type = "button";
        button.className = "dast-session-select";
        button.setAttribute("aria-current", String(item === session));
        const name = document.createElement("strong");
        name.textContent = item.task.document.title || "New target";
        const status = document.createElement("small");
        const deleting = item.task.deleting || Array.from(this.pending.values()).some(
          (operation) => operation.session === item && operation.decision.action === "delete",
        );
        status.textContent = deleting ? "Deleting…" : item.task.provider_state || "Loading form…";
        button.append(name);
        button.onclick = () => this.selectSession(item);
        const footer = document.createElement("div");
        footer.className = "dast-session-footer";
        footer.append(status);
        const action = item.document?.actions.find((action) => action.id === "delete");
        if (action || !item.task.provider_task_id) {
          const remove = document.createElement("button");
          remove.type = "button";
          remove.className = "dast-session-delete";
          remove.setAttribute("aria-label", `Delete onboarding task: ${name.textContent}`);
          remove.title = "Delete onboarding task";
          remove.disabled = !this.online || Boolean(deleting);
          const icon = document.createElement("span");
          icon.className = "fa-solid fa-trash-can";
          icon.setAttribute("aria-hidden", "true");
          remove.append(icon);
          remove.onclick = () => this.confirmDelete(item, action);
          footer.append(remove);
        }
        card.append(button, footer);
        return card;
      }),
    );
    if (!session) {
      this.node("chat-host").replaceChildren();
      this.node("document").replaceChildren();
      this.node("title").textContent = "Target onboarding";
      this.node("state").textContent = "";
      this.node("connection").textContent = this.online
        ? "Connected to AIST"
        : "Loading…";
      this.node("fetched").textContent = "";
      this.node("binding-results").replaceChildren();
      this.node("chat-status").textContent =
        "Open a conversation or add a new target.";
      return;
    }
    session.update(session.task, this.online);
    this.node("conversation").classList.toggle(
      "dast-intake",
      !session.document?.blocks.some((block) => block.kind === "conversation"),
    );
    this.node("title").textContent =
      session.task.document.title || "Loading the form from DAST…";
    this.node("state").textContent = session.task.provider_state;
    this.node("connection").textContent = !this.online
      ? "Connection interrupted · input retained"
      : session.task.error_code ||
        (session.task.fetched_at
          ? "Connected to AIST"
          : "Waiting for DAST response");
    this.node("fetched").textContent = session.task.fetched_at
      ? `Last DAST response: ${new Date(session.task.fetched_at).toLocaleString()}`
      : "No DAST response yet";
    this.node("chat-status").textContent = session.document
      ? "Messages continue this onboarding session. Credentials remain in DAST."
      : "Waiting for DAST to provide the initial form.";
    const results = Object.values(session.task.binding_results ?? {});
    this.node("binding-results").replaceChildren(
      ...results.map((result) => {
        const row = document.createElement("p");
        row.textContent = `${result.target}: ${result.binding_id ? "Binding created for this project. Scan launch is a separate action." : result.error_code || "Waiting for catalog synchronization and binding."}`;
        return row;
      }),
    );
  }

  private confirmDelete(session: Conversation, action?: OnboardingAction): void {
    const host = document.createElement("div");
    this.root.append(host);
    const view = createRoot(host);
    const running = ["queued", "researching", "publishing"].includes(session.task.provider_state);
    const close = () => { view.unmount(); host.remove(); };
    view.render(createElement(AdminTheme, { children: createElement(Modal, {
      open: true, getContainer: false, title: "Delete onboarding task?", width: 480,
      okText: running ? "Stop and delete" : "Delete task", cancelText: "Keep task",
      okButtonProps: { danger: true }, cancelButtonProps: { autoFocus: true },
      onCancel: close,
      onOk: () => {
        close();
        if (this.sessions.get(session.task.id) !== session) return;
        session.task.deleting = true;
        const deletion = session.document?.actions.find((item) => item.id === "delete") ?? action ?? {
          id: "delete", method: "DELETE", href: "", label: "Delete task", input_key: "",
          form_schema: {}, ui_schema: {}, context: {},
        } as OnboardingAction;
        void this.send(session, deletion, {}).catch((failure) => {
          session.task.deleting = false;
          this.error(toUserMessage(failure));
          this.display();
        });
        this.display();
      },
    }, createElement("p", null, action?.confirmation ||
      "This deletes the onboarding task, its chat and attached inputs. Any active investigation will be stopped. Published targets and bindings will remain available.")) }));
  }

  private received(event: HtmxEvent): void {
    const { elt, xhr } = event.detail;
    if (!this.root.contains(elt) || !xhr) return;
    if (elt === this.poll) {
      // A response from the previous project must never update the newly opened editor.
      if (
        !this.project ||
        (xhr.responseURL &&
          new URL(xhr.responseURL).pathname !==
            this.route("projectUrl", this.project.projectId))
      )
        return;
      if (xhr.status !== 200) {
        this.online = false;
        this.error(
          "Could not refresh the conversation. Your input is retained.",
        );
        this.display();
        return;
      }
      try {
        const tasks = JSON.parse(xhr.responseText) as Task[];
        if (!Array.isArray(tasks)) throw new Error("Invalid task list");
        if (!this.online) this.error("");
        this.online = true;
        tasks.forEach((task) => {
          task.deleting ||= Array.from(this.pending.values()).some(
            (operation) => operation.session.task.id === task.id && operation.decision.action === "delete",
          );
          this.session(task).update(task, true);
        });
        const present = new Set(tasks.map((task) => task.id));
        for (const [id, session] of this.sessions) {
          if (present.has(id)) continue;
          const deleting = session.task.deleting || Array.from(this.pending.values()).some(
            (operation) => operation.session === session && operation.decision.action === "delete",
          );
          if (!deleting && !this.listed.has(id)) continue;
          for (const operation of this.pending.values()) {
            if (operation.session === session)
              this.settle(operation, {
                request_id: operation.decision.request_id,
                state: operation.decision.action === "delete" ? "accepted" : "refused",
                error_code: operation.decision.action === "delete" ? "" : "Conversation deleted; delivery is no longer available.",
              });
          }
          session.destroy();
          this.sessions.delete(id);
          if (this.selected === session) this.selected = undefined;
        }
        this.listed = present;
        const bindings = JSON.stringify(
          tasks.map((task) => task.binding_results),
        );
        if (bindings !== this.bindingFingerprint) {
          this.bindingFingerprint = bindings;
          void this.bindings?.refresh();
        }
        if (!this.selected && tasks.length)
          this.selectSession(this.session(tasks[0]));
        else this.display();
      } catch {
        this.online = false;
        this.error(
          "The server returned an unreadable conversation. Refresh before continuing.",
        );
        this.display();
      }
    } else {
      const request = elt.dataset.request;
      const operation = request && this.pending.get(request);
      if (!operation || xhr.status !== 200) return;
      try {
        this.settle(
          operation,
          JSON.parse(xhr.responseText) as OnboardingReceipt,
        );
      } catch {
        this.error(
          "Could not read the delivery receipt; the original request is retained.",
        );
      }
    }
  }

  private send(
    session: Conversation,
    action: OnboardingAction,
    values: Record<string, unknown>,
    file?: File | File[],
  ): Promise<void> {
    const descriptor = session.document;
    if (!descriptor && action.id !== "delete")
      return Promise.reject(new Error("Provider form is not ready."));
    const decision: OnboardingDecision = structuredClone({
      request_id: crypto.randomUUID(),
      action: action.id,
      values,
      context: action.context ?? {},
      descriptor_digest: descriptor?.descriptor_digest ?? "",
    });
    return new Promise((resolve, reject) => {
      const poll = this.receiptTemplate.cloneNode(true) as HTMLElement;
      poll.removeAttribute("data-dast");
      poll.dataset.request = decision.request_id;
      poll.setAttribute(
        "hx-get",
        this.route("receiptUrl")
          .replace(TASK_PLACEHOLDER, session.task.id)
          .replace(REQUEST_PLACEHOLDER, decision.request_id),
      );
      this.root.append(poll);
      window.htmx.process(poll);
      const operation: Pending = {
        session,
        decision,
        file,
        poll,
        resolve,
        reject,
        sending: false,
        retry: false,
      };
      this.pending.set(decision.request_id, operation);
      void this.transmit(operation);
    });
  }

  private async transmit(operation: Pending): Promise<void> {
    if (
      operation.sending ||
      this.pending.get(operation.decision.request_id) !== operation
    )
      return;
    operation.sending = true;
    operation.retry = false;
    this.deliveryStatus();
    try {
      const url = this.taskUrl(operation.session.task.id);
      let receipt: OnboardingReceipt;
      if (operation.file) {
        const form = new FormData();
        form.append("command", JSON.stringify(operation.decision));
        if (Array.isArray(operation.file))
          operation.file.forEach((file) => form.append("attachments", file));
        else form.append("attachment", operation.file);
        receipt = await postFormData<OnboardingReceipt>(url, form);
      } else
        receipt = await fetchJson<OnboardingReceipt>(url, {
          method: operation.decision.action === "delete" ? "DELETE" : "POST",
          body: JSON.stringify(operation.decision),
        });
      this.settle(operation, receipt);
    } catch (failure) {
      if (this.pending.get(operation.decision.request_id) !== operation) return;
      if (
        failure instanceof ApiError &&
        failure.status >= 400 &&
        failure.status < 500 &&
        ![408, 429].includes(failure.status)
      ) {
        this.settle(operation, {
          request_id: operation.decision.request_id,
          state: "refused",
          error_code: toUserMessage(failure),
        });
      } else {
        operation.retry = true;
      }
    } finally {
      operation.sending = false;
      this.deliveryStatus();
    }
  }

  private deliveryStatus(): void {
    const region = this.node("delivery");
    region.replaceChildren();
    for (const operation of this.pending.values()) {
      if (!operation.retry && !operation.sending) continue;
      const row = document.createElement("div");
      const label = document.createElement("span");
      label.textContent = operation.sending
        ? "Sending request… "
        : "Delivery was not confirmed. Your original request is retained. ";
      row.append(label);
      if (operation.retry) {
        const retry = document.createElement("button");
        retry.type = "button";
        retry.className = "btn btn-default";
        retry.textContent = "Retry delivery";
        retry.onclick = () => {
          void this.transmit(operation);
        };
        row.append(retry);
      }
      region.append(row);
    }
    region.hidden = !region.childElementCount;
  }

  private settle(operation: Pending, receipt: OnboardingReceipt): void {
    if (receipt.request_id !== operation.decision.request_id)
      throw new Error("Unexpected request identity.");
    if (receipt.state === "pending") return;
    if (!this.pending.has(receipt.request_id)) return;
    this.pending.delete(receipt.request_id);
    this.deliveryStatus();
    window.htmx.remove(operation.poll);
    if (receipt.state === "accepted") {
      if (operation.decision.action === "delete") operation.session.task.deleting = true;
      operation.resolve();
      this.error("");
    } else {
      if (operation.decision.action === "delete") operation.session.task.deleting = false;
      this.error(receipt.error_code);
      operation.reject(new Error(receipt.error_code));
    }
    this.display();
    this.refresh();
  }
}

const root = document.getElementById("aist-project-dast");
const modal = document.getElementById("aistProjectModal");
if (root && modal instanceof HTMLDialogElement) new ProjectDast(root, modal);
