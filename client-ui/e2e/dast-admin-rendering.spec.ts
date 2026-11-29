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
