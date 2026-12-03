import { expect, test } from "@playwright/test";
import { fileURLToPath } from "node:url";
import { build } from "vite";
import type { SchemaEditor } from "../src/admin/dast/forms";
import type { DocumentView } from "../src/admin/dast/document";
import type { OnboardingDocument } from "../src/lib/dastOnboarding";

declare global {
  interface Window {
    AdminDastRendering: {
      SchemaEditor: typeof SchemaEditor;
      DocumentView: typeof DocumentView;
    };
    schemaEditor: SchemaEditor;
    documentView: DocumentView;
    submitted: Record<string, unknown>[];
    providerExecuted?: boolean;
  }
}
let renderer: string;
test.beforeAll(async () => {
  const result = await build({
    configFile: false,
    logLevel: "silent",
    define: { "process.env.NODE_ENV": JSON.stringify("production") },
    build: {
      write: false,
      lib: {
        entry: fileURLToPath(
          new URL("./fixtures/admin-dast-rendering.ts", import.meta.url),
        ),
        name: "AdminDastRendering",
        formats: ["iife"],
      },
    },
  });
  const outputs = Array.isArray(result) ? result : [result];
  renderer = outputs
    .flatMap((output) => ("output" in output ? output.output : []))
    .filter((output) => output.type === "chunk")
    .map((output) => output.code)
    .join("\n");
});
test.beforeEach(async ({ page }) => {
  await page.setContent('<main id="form"></main>');
  await page.addScriptTag({ content: renderer });
});

function descriptor(
  defaults: Record<string, unknown>,
  digest: string,
): OnboardingDocument {
  return {
    contract_version: 1,
    descriptor_digest: digest,
    title: "Investigation",
    description: "",
    required_renderers: ["form"],
    blocks: [],
    data: {},
    actions: [
      {
        id: "configure",
        label: "Update investigation settings",
        method: "PATCH",
        href: "/configure",
        input_key: "values",
        transport: "json",
        confirmation: "",
        context: { revision: digest },
        form_schema: {
          type: "object",
          properties: {
            prompt: { type: "string", title: "Prompt" },
            auto_register: { type: "boolean", title: "Auto registration" },
            auto_bind: { type: "boolean", title: "Create binding" },
          },
          default: defaults,
        },
        ui_schema: {},
      },
    ],
  };
}

test("provider enum keys and nested values remain inert without changing submitted data", async ({
  page,
}) => {
  const key = '<img src="invalid" onerror="window.providerExecuted=true">';
  const values = {
    choice: { [key]: [{ [key]: "literal value" }] },
    list: [{ [key]: "another value" }],
  };
  const result = await page.evaluate(
    async ({ values }) => {
      window.schemaEditor = new window.AdminDastRendering.SchemaEditor(
        document.getElementById("form")!,
        {
          type: "object",
          properties: {
            choice: { type: "object", enum: [values.choice] },
            list: { type: "array", enum: [values.list] },
          },
          default: values,
        },
      );
      await window.schemaEditor.ready;
      return window.schemaEditor.value();
    },
    { values },
  );
  await expect(page.locator("#form")).toContainText(JSON.stringify(key));
  await expect(
    page.locator("#form img, #form script, #form iframe"),
  ).toHaveCount(0);
  expect(await page.evaluate(() => window.providerExecuted ?? false)).toBe(
    false,
  );
  expect(result).toEqual(values);
});

test("provider field names, titles and descriptions stay plain text at every form depth", async ({ page }) => {
  const key = '<img src="https://schema-display.invalid/probe" onerror="window.providerExecuted=true">';
  const requests: string[] = [];
  await page.route("https://schema-display.invalid/**", route => { requests.push(route.request().url()); return route.abort(); });
  const values = { [key]: "top-level", titled: "explicit", nested: { [key]: "nested" }, additional: { [key]: "dynamic" }, rows: [{ [key]: "array item" }] };
  const result = await page.evaluate(async ({ key, values }) => {
    window.schemaEditor = new window.AdminDastRendering.SchemaEditor(document.getElementById("form")!, {
      type: "object", properties: {
        [key]: { type: "string" },
        titled: { type: "string", title: key, description: key },
        nested: { type: "object", properties: { [key]: { type: "string" } } },
        additional: { type: "object", additionalProperties: { type: "string" } },
        rows: { type: "array", items: { type: "object", properties: { [key]: { type: "string" } } } },
      }, default: values,
    });
    await window.schemaEditor.ready;
    await new Promise(resolve => requestAnimationFrame(resolve));
    return window.schemaEditor.value();
  }, { key, values });
  await expect(page.locator("#form")).toContainText(key);
  await expect(page.locator("#form img, #form script, #form iframe")).toHaveCount(0);
  expect(await page.evaluate(() => window.providerExecuted ?? false)).toBe(false);
  expect(requests).toEqual([]);
  expect(result).toEqual(values);
});

test("refresh adopts provider settings and preserves only operator-edited fields", async ({
  page,
}) => {
  await page.evaluate(
    (doc) => {
      window.submitted = [];
      window.documentView = new window.AdminDastRendering.DocumentView(
        document.getElementById("form")!,
        async (_action, values) => {
          window.submitted.push(values);
        },
      );
      window.documentView.update(doc, false);
    },
    descriptor(
      { prompt: "Original", auto_register: true, auto_bind: true },
      "one",
    ),
  );
  await expect(page.getByLabel("Auto registration")).toBeChecked();
  await page.evaluate(
    (doc) => window.documentView.update(doc, false),
    descriptor(
      { prompt: "Original", auto_register: false, auto_bind: true },
      "two",
    ),
  );
  await expect(page.getByLabel("Auto registration")).not.toBeChecked();
  await page.getByLabel("Prompt").fill("My unsent instructions");
  await page.evaluate(
    (doc) => window.documentView.update(doc, false),
    descriptor(
      { prompt: "Original", auto_register: false, auto_bind: false },
      "three",
    ),
  );
  await expect(page.getByLabel("Prompt")).toHaveValue("My unsent instructions");
  await expect(page.getByLabel("Create binding")).not.toBeChecked();
  await page
    .getByRole("button", { name: "Update investigation settings", exact: true })
    .click();
  expect(await page.evaluate(() => window.submitted)).toEqual([
    {
      prompt: "My unsent instructions",
      auto_register: false,
      auto_bind: false,
    },
  ]);
});

test("concurrent changes to an edited field require a visible operator decision", async ({
  page,
}) => {
  await page.evaluate(
    (doc) => {
      window.submitted = [];
      window.documentView = new window.AdminDastRendering.DocumentView(
        document.getElementById("form")!,
        async (_action, values) => {
          window.submitted.push(values);
        },
      );
      window.documentView.update(doc, false);
    },
    descriptor(
      { prompt: "Original", auto_register: true, auto_bind: true },
      "one",
    ),
  );
  await page.getByLabel("Prompt").fill("My unsent instructions");
  await page.evaluate(
    (doc) => window.documentView.update(doc, false),
    descriptor(
      {
        prompt: "Other operator instructions",
        auto_register: false,
        auto_bind: true,
      },
      "two",
    ),
  );
  await expect(
    page.getByText("DAST changed a field you edited.", { exact: false }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", {
      name: "Update investigation settings",
      exact: true,
    }),
  ).toBeDisabled();
  await page.getByRole("button", { name: "Keep my edited fields" }).click();
  await expect(page.getByLabel("Prompt")).toHaveValue("My unsent instructions");
  await expect(page.getByLabel("Auto registration")).not.toBeChecked();
  await page
    .getByRole("button", { name: "Update investigation settings", exact: true })
    .click();
  expect(await page.evaluate(() => window.submitted)).toEqual([
    { prompt: "My unsent instructions", auto_register: false, auto_bind: true },
  ]);
});

test("admin array controls have visible icons and validation uses field labels", async ({ page }) => {
  await page.evaluate(async () => {
    window.schemaEditor = new window.AdminDastRendering.SchemaEditor(document.getElementById("form")!, {
      type: "object", required: ["investigation"], properties: {
        investigation: { type: "string", title: "What should DAST investigate?" },
        resource_refs: { type: "array", title: "Resources", items: { type: "string", title: "Resource reference" } },
      },
    });
    await window.schemaEditor.ready;
  });
  const add = page.getByRole("button", { name: /add/i });
  await expect(add).toBeVisible();
  await expect(add.locator("svg")).toBeVisible();
  await add.click();
  await page.getByLabel("Resource reference").fill("resource:uploaded-1");
  expect(await page.evaluate(() => window.schemaEditor.value())).toMatchObject({ resource_refs: ["resource:uploaded-1"] });
  const messages = await page.evaluate(() => window.schemaEditor.validationMessages());
  expect(messages.join(" ")).toContain("What should DAST investigate?");
  expect(messages.join(" ")).not.toMatch(/must have required property|\.resource_refs/);
});

test("attachment picker keeps the file local until the offered command is confirmed", async ({ page }) => {
  await page.evaluate((doc) => {
    const action = doc.actions[0];
    action.label = "Attach a resource";
    action.transport = "file";
    action.file_name_field = "name";
    action.form_schema = { type: "object", required: ["name"], properties: { name: { type: "string", title: "File name", minLength: 1 } } };
    window.submitted = [];
    window.documentView = new window.AdminDastRendering.DocumentView(document.getElementById("form")!, async (_action, values, file) => {
      window.submitted.push({ ...values, bytes: file instanceof File ? file.size : undefined, file: file instanceof File ? file.name : undefined });
    });
    window.documentView.update(doc, false);
  }, descriptor({}, "upload"));
  await page.getByRole("button", { name: "Attach a resource", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("Drag a file here or click to choose")).toBeVisible();
  await dialog.locator('input[type="file"]').setInputFiles({ name: "specification.txt", mimeType: "text/plain", buffer: Buffer.from("API specification") });
  await expect(dialog.getByLabel("File name")).toHaveValue("specification.txt");
  expect(await page.evaluate(() => window.submitted)).toEqual([]);
  await dialog.getByRole("button", { name: "Attach a resource", exact: true }).click();
  await expect(dialog).not.toBeVisible();
  expect(await page.evaluate(() => window.submitted)).toEqual([{ name: "specification.txt", file: "specification.txt", bytes: 17 }]);
});

test("an upload survives a provider form refresh and delivery failure without retaining old confirmation", async ({ page }) => {
  const doc = descriptor({}, "upload-v1");
  Object.assign(doc.actions[0], { label: "Attach a resource", transport: "file", file_name_field: "name", confirmation: "Confirm this upload",
    form_schema: { type: "object", required: ["kind", "name"], properties: {
      kind: { type: "string", title: "Resource type", oneOf: [{ const: "provider-document", title: "Document" }, { const: "provider-access", title: "Access" }] },
      name: { type: "string", title: "File name", minLength: 1 },
    } },
  });
  await page.evaluate(doc => {
    window.submitted = [];
    window.documentView = new window.AdminDastRendering.DocumentView(document.getElementById("form")!, async (_action, values, file) => {
      window.submitted.push({ ...values, file: file instanceof File ? file.name : undefined });
      if (window.submitted.length === 1) throw new Error("Connection interrupted");
    });
    window.documentView.update(doc, false);
  }, doc);
  await page.getByRole("button", { name: "Attach a resource", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByText("Access", { exact: true }).click();
  await dialog.locator('input[type="file"]').setInputFiles({ name: "access.json", mimeType: "application/json", buffer: Buffer.from("{}") });
  await dialog.getByLabel("Confirm this upload", { exact: true }).check();
  doc.descriptor_digest = "upload-v2";
  doc.actions[0].form_schema.properties!.note = { type: "string", title: "Operator note" };
  await page.evaluate(doc => window.documentView.update(doc, false), doc);
  await expect(dialog.getByLabel("Confirm this upload", { exact: true })).not.toBeChecked();
  await expect(dialog.getByLabel("File name", { exact: true })).toHaveValue("access.json");
  await expect(dialog.getByRole("radio", { name: "Access", exact: true })).toBeChecked();
  await dialog.getByLabel("Confirm this upload", { exact: true }).check();
  await dialog.getByRole("button", { name: "Attach a resource", exact: true }).click();
  await expect(dialog).toContainText("Connection interrupted");
  await expect(dialog.getByLabel("File name", { exact: true })).toHaveValue("access.json");
  await dialog.getByRole("button", { name: "Attach a resource", exact: true }).click();
  await expect(dialog).not.toBeVisible();
  expect(await page.evaluate(() => window.submitted)).toEqual([
    { kind: "provider-access", name: "access.json", file: "access.json" },
    { kind: "provider-access", name: "access.json", file: "access.json" },
  ]);
});

test("initial attachments preserve edited fields through refresh, removal and one submission", async ({
  page,
}) => {
  const doc = descriptor({}, "initial-one");
  Object.assign(doc.actions[0], {
    label: "Start investigation",
    transport: "multipart",
    file_input: {
      field: "materials",
      label: "Add attachment",
      file_name_field: "name",
    },
    form_schema: {
      type: "object",
      properties: {
        target: { type: "string", title: "Target address", default: "" },
        context: { type: "string", title: "Context", default: "" },
        materials: {
          type: "array",
          items: {
            type: "object",
            required: ["name"],
            properties: {
              name: { type: "string", title: "File name", minLength: 1 },
            },
          },
        },
      },
    },
  });
  await page.evaluate((doc) => {
    window.submitted = [];
    window.documentView = new window.AdminDastRendering.DocumentView(
      document.getElementById("form")!,
      async (_action, values, files) => {
        window.submitted.push({
          ...values,
          files: await Promise.all(
            (Array.isArray(files) ? files : []).map(async (file) => ({
              name: file.name,
              content: await file.text(),
            })),
          ),
        });
      },
    );
    window.documentView.update(doc, false);
  }, doc);
  await page
    .getByLabel("Target address", { exact: true })
    .fill("https://example.test");
  await page
    .getByLabel("Context", { exact: true })
    .fill("Use the reader account");
  for (const name of ["notes.txt", "access.json"]) {
    await page
      .getByRole("button", { name: "Add attachment", exact: true })
      .click();
    const dialog = page.getByRole("dialog");
    await dialog
      .locator('input[type="file"]')
      .setInputFiles({
        name,
        mimeType: "text/plain",
        buffer: Buffer.from(name),
      });
    await dialog
      .getByRole("button", { name: "Add attachment", exact: true })
      .click();
    await expect(dialog).not.toBeVisible();
    await expect(
      page.getByLabel("Target address", { exact: true }),
    ).toHaveValue("https://example.test");
    await expect(page.getByLabel("Context", { exact: true })).toHaveValue(
      "Use the reader account",
    );
  }
  doc.descriptor_digest = "initial-two";
  doc.actions[0].form_schema.properties!.new_option = {
    type: "boolean",
    default: true,
  };
  await page.evaluate((doc) => window.documentView.update(doc, false), doc);
  await expect(page.getByLabel("Target address", { exact: true })).toHaveValue(
    "https://example.test",
  );
  await page
    .locator(".dast-attachment > span .ant-upload-list-item")
    .filter({ hasText: "notes.txt" })
    .getByRole("button", { name: "delete" })
    .click();
  expect(await page.evaluate(() => window.submitted)).toEqual([]);
  await page
    .getByRole("button", { name: "Start investigation", exact: true })
    .click();
  await expect
    .poll(() => page.evaluate(() => window.submitted))
    .toEqual([
      {
        target: "https://example.test",
        context: "Use the reader account",
        new_option: true,
        materials: [{ name: "access.json" }],
        files: [{ name: "access.json", content: "access.json" }],
      },
    ]);
});
