import { fetchJson, toUserMessage } from "../../lib/api";
import type { DastProjectBinding, DastTarget } from "../../lib/queries";
import { targetRequiresSourceRepository } from "../../lib/dast";
import { SchemaEditor } from "./forms";

export class Bindings {
  private editor?: SchemaEditor;
  private generation = 0;
  private editorGeneration = 0;
  private destroyed = false;
  private saving = false;
  constructor(
    private list: HTMLElement,
    private host: HTMLElement,
    private url: string,
    private catalogUrl: string,
    private detailUrl: string,
    private error: (message: string) => void,
  ) {}

  async refresh(): Promise<void> {
    if (this.destroyed) return;
    const generation = ++this.generation;
    try {
      const bindings = await fetchJson<DastProjectBinding[]>(this.url);
      if (generation !== this.generation) return;
      this.list.replaceChildren();
      for (const binding of bindings) {
        const row = document.createElement("article");
        row.className = "dast-binding";
        const title = document.createElement("strong");
        title.textContent =
          binding.target.display_name || binding.target.provider_id;
        const readiness = document.createElement("p");
        readiness.textContent = binding.readiness.ready
          ? "Ready to launch"
          : binding.readiness.issues.map((issue) => issue.detail).join("; ");
        const edit = document.createElement("button");
        edit.type = "button";
        edit.className = "btn btn-default";
        edit.textContent = "Edit binding";
        edit.onclick = () => {
          void this.edit(binding);
        };
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "btn btn-default";
        remove.textContent = "Remove binding";
        remove.onclick = async () => {
          if (this.saving) return;
          if (
            !window.confirm(
              `Remove binding for ${binding.target.display_name || binding.target.provider_id}?`,
            )
          )
            return;
          this.setSaving(true);
          try {
            await fetchJson(this.detailUrl.replace("/0/", `/${binding.id}/`), {
              method: "DELETE",
            });
            if (this.destroyed) return;
            this.editorGeneration++;
            this.editor?.destroy();
            this.editor = undefined;
            this.host.replaceChildren();
            await this.refresh();
          } catch (failure) {
            if (!this.destroyed) this.error(toUserMessage(failure));
          } finally {
            this.setSaving(false);
          }
        };
        row.append(title, readiness, edit, remove);
        this.list.append(row);
        edit.disabled = this.saving;
        remove.disabled = this.saving;
      }
      if (!bindings.length)
        this.list.textContent = "No targets bound to this project yet.";
    } catch (failure) {
      if (generation === this.generation) this.error(toUserMessage(failure));
    }
  }

  async edit(binding?: DastProjectBinding): Promise<void> {
    if (this.saving) return;
    const generation = ++this.editorGeneration;
    try {
      const [targets, current] = await Promise.all([
        fetchJson<DastTarget[]>(this.catalogUrl),
        binding
          ? fetchJson<DastProjectBinding[]>(this.url)
          : Promise.resolve(undefined),
      ]);
      if (this.destroyed || generation !== this.editorGeneration) return;
      if (binding && current) {
        binding = current.find((item) => item.id === binding!.id);
        if (!binding) {
          this.error("This binding was removed. Refresh the binding list.");
          return;
        }
      }
      this.editor?.destroy();
      this.host.replaceChildren();
      const form = document.createElement("form");
      form.noValidate = true;
      const target = document.createElement("select");
      target.className = "form-control";
      target.setAttribute("aria-label", "DAST target");
      for (const item of targets.filter((item) => item.is_available))
        target.add(
          new Option(item.display_name || item.provider_id, String(item.id)),
        );
      if (binding) {
        target.value = String(binding.target.id);
        target.disabled = true;
        target.dataset.fixed = "true";
      }
      const source = document.createElement("select");
      source.className = "form-control";
      source.setAttribute("aria-label", "Source repository");
      const enabledLabel = document.createElement("label");
      const enabled = document.createElement("input");
      enabled.type = "checkbox";
      enabled.checked = binding?.enabled ?? true;
      enabledLabel.append(enabled, document.createTextNode(" Binding enabled"));
      const fields = document.createElement("div");
      const save = document.createElement("button");
      save.type = "submit";
      save.className = "btn btn-primary";
      save.textContent = "Save binding";
      const selected = () =>
        targets.find((item) => String(item.id) === target.value);
      const change = () => {
        this.editor?.destroy();
        fields.replaceChildren();
        source.replaceChildren();
        const item = selected();
        save.disabled = this.saving || !item;
        if (!item) return;
        source.hidden = !targetRequiresSourceRepository(item);
        item.repository_keys.forEach((key) => source.add(new Option(key, key)));
        if (binding?.target.id === item.id)
          source.value = binding.source_repo_key;
        this.editor = new SchemaEditor(
          fields,
          item.parameter_schema,
          {},
          binding?.target.id === item.id
            ? binding.parameter_snapshot
            : item.provider_defaults,
        );
      };
      target.onchange = change;
      form.append(target, source, enabledLabel, fields, save);
      this.host.append(form);
      change();
      form.onsubmit = async (event) => {
        event.preventDefault();
        const item = selected();
        if (!item || !this.editor || save.disabled || this.saving) return;
        await this.editor.ready;
        if (!this.editor.valid()) {
          this.error(this.editor.validationMessages().join(" "));
          return;
        }
        save.disabled = true;
        this.setSaving(true);
        try {
          await fetchJson(this.url, {
            method: "POST",
            body: JSON.stringify({
              target_id: item.id,
              capability_revision: item.capability_revision,
              schema_digest: item.schema_digest,
              source_repo_key: targetRequiresSourceRepository(item)
                ? source.value
                : "",
              enabled: enabled.checked,
              parameter_snapshot: this.editor.value(),
            }),
          });
          if (this.destroyed || generation !== this.editorGeneration) return;
          this.editor.destroy();
          this.editor = undefined;
          this.host.replaceChildren();
          await this.refresh();
        } catch (failure) {
          if (this.destroyed || generation !== this.editorGeneration) return;
          this.error(toUserMessage(failure));
          save.disabled = false;
        } finally {
          this.setSaving(false);
        }
      };
    } catch (failure) {
      if (!this.destroyed && generation === this.editorGeneration)
        this.error(toUserMessage(failure));
    }
  }
  private setSaving(saving: boolean): void {
    this.saving = saving;
    if (this.destroyed) return;
    this.list.querySelectorAll("button").forEach((button) => {
      button.disabled = saving;
    });
    this.host
      .querySelectorAll<HTMLSelectElement>("form > select")
      .forEach((select) => {
        // An existing binding cannot be moved to another target by editing it.
        select.disabled =
          saving ||
          (select === this.host.querySelector("select") &&
            Boolean(select.dataset.fixed));
      });
    this.host
      .querySelectorAll<HTMLButtonElement>('button[type="submit"]')
      .forEach((button) => {
        button.disabled = saving;
      });
    this.editor?.disable(saving);
    const add = this.host.parentElement?.querySelector<HTMLButtonElement>(
      '[data-dast="add-binding"]',
    );
    if (add) add.disabled = saving;
    const enabled = this.host.querySelector<HTMLInputElement>(
      'form > label > input[type="checkbox"]',
    );
    if (enabled) enabled.disabled = saving;
  }
  destroy(): void {
    this.destroyed = true;
    this.generation++;
    this.editor?.destroy();
    this.host.replaceChildren();
    this.list.replaceChildren();
  }
}
