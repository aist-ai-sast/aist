import type { RJSFSchema } from "@rjsf/utils";
import { useState } from "react";
import { createRoot } from "react-dom/client";
import "../../src/admin/dast/index";
import { AdminTheme } from "../../src/admin/shared/AdminTheme";
import SchemaForm, { schemaFormDefaults, schemaFormErrors } from "../../src/components/SchemaForm";

/** The shared form as the admin panel shows it; returns what the operator entered so far. */
export function showSchemaForm(container: HTMLElement, schema: RJSFSchema) {
  let entered = schemaFormDefaults(schema);
  function Form() {
    const [values, setValues] = useState(entered);
    entered = values;
    return <SchemaForm schema={schema} formData={values} presentation="admin" tagName="div"
      onChange={(event) => setValues(event.formData ?? {})} onSubmit={() => {}} />;
  }
  createRoot(container).render(<AdminTheme><Form /></AdminTheme>);
  return { value: () => entered, messages: () => schemaFormErrors(schema, entered).map((error) => error.stack) };
}
