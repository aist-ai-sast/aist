import type { RJSFSchema, UiSchema } from "@rjsf/utils";
import { createElement } from "react";
import { flushSync } from "react-dom";
import { createRoot, type Root } from "react-dom/client";
import { AdminTheme } from "../shared/AdminTheme";
import SchemaForm, {
  schemaFormDefaults,
  schemaFormErrors,
} from "../../components/SchemaForm";

/** Mount the shared form in the native admin dialog; its owner sends commands. */
export class SchemaEditor {
  private root: Root;
  private data: Record<string, unknown>;
  private disabled = false;
  private showErrors = false;
  readonly ready: Promise<void>;

  constructor(
    container: HTMLElement,
    private schema: RJSFSchema,
    private ui: UiSchema = {},
    value?: Record<string, unknown>,
    private fileField?: string,
  ) {
    this.root = createRoot(container);
    this.data = structuredClone(schemaFormDefaults(schema, value));
    this.render();
    this.ready = Promise.resolve();
  }

  private render(): void {
    flushSync(() =>
      this.root.render(
        createElement(AdminTheme, {
          children: createElement(SchemaForm, {
            schema: this.schema,
            uiSchema: this.fileField
              ? { ...this.ui, [this.fileField]: { "ui:field": () => null } }
              : this.ui,
            formData: this.data,
            presentation: "admin",
            tagName: "div",
            disabled: this.disabled,
            liveValidate: this.showErrors,
            onChange: (event) => {
              this.data = event.formData ?? {};
            },
            onSubmit: () => {},
          }),
        }),
      ),
    );
  }

  value(): Record<string, unknown> {
    return structuredClone(this.data);
  }
  setValue(value: Record<string, unknown>): void {
    this.data = structuredClone(value);
    this.render();
  }
  valid(): boolean {
    this.showErrors = true;
    this.render();
    return schemaFormErrors(this.schema, this.data, this.ui).length === 0;
  }
  validationMessages(): string[] {
    return schemaFormErrors(this.schema, this.data, this.ui).map(
      (error) => error.stack,
    );
  }
  disable(disabled: boolean): void {
    this.disabled = disabled;
    this.render();
  }
  destroy(): void {
    this.root.unmount();
  }
}
