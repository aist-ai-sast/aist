import { expect, test } from "@playwright/test";
import { fileURLToPath } from "node:url";
import { build } from "vite";
import type { SchemaEditor } from "../src/admin/dast/forms";
import type { DocumentView } from "../src/admin/dast/document";
import type { OnboardingDocument } from "../src/lib/dastOnboarding";
import type { Conversation, Task } from "../src/admin/dast/session";
import type { ProjectDast } from "../src/admin/dast/index";

declare global {
  interface Window {
    AdminDastRendering: {
      SchemaEditor: typeof SchemaEditor;
      DocumentView: typeof DocumentView;
      Conversation: typeof Conversation;
      ProjectDast: typeof ProjectDast;
    };
    schemaEditor: SchemaEditor;
    documentView: DocumentView;
    conversation: Conversation;
    submitted: Record<string, unknown>[];
    providerExecuted?: boolean;
  }
}
let renderer: string;
test.beforeAll(async () => {
  test.setTimeout(120_000);
  const result = await build({
    configFile: false,
    logLevel: "silent",
    define: { "process.env.NODE_ENV": JSON.stringify("production") },
    build: {
      write: false,
      minify: false,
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

test("research progress updates in place, preserves reading position and keeps provider text inert", async ({ page }) => {
  await page.evaluate(() => {
    const task: Task = {
      id: "task", integration: 1, provider_revision: 1, provider_state: "researching",
      error_code: "", created: new Date().toISOString(), fetched_at: null,
      document: {
        contract_version: 1, descriptor_digest: "progress", title: "Research", description: "",
        required_renderers: ["conversation"],
        blocks: [{ id: "conversation", kind: "conversation", title: "Conversation", data_key: "messages" }],
        data: { messages: [
          { id: "history", author: "dast", body: "Existing research.\n\n".repeat(60), created_at: new Date().toISOString() },
          { id: "turn", author: "dast", body: "", created_at: new Date().toISOString(),
            progress: { text: "Inspecting the repository", completed_at: null } },
        ] },
        actions: [{ id: "message", label: "Send", method: "POST", href: "message", after_block: "conversation",
          input_key: "values", form_schema: { type: "object", required: ["body"], properties: { body: { type: "string" } } },
          ui_schema: { body: { "ui:widget": "textarea" } } }],
      },
    };
    window.conversation = new window.AdminDastRendering.Conversation(task, async () => undefined);
    window.conversation.chat.style.cssText = "display:block;height:420px;width:600px";
    document.getElementById("form")!.append(window.conversation.chat, window.conversation.documentRoot);
    window.conversation.update(task, true);
  });
  const progress = page.locator("deep-chat details.dast-research");
  await expect(progress).toHaveCount(1);
  await progress.locator("summary").click();
  const input = page.locator('deep-chat [contenteditable="true"]');
  await input.fill("Keep this unsent reply");
  await page.locator("deep-chat #messages").evaluate((node) => { node.scrollTop = 0; });
  await page.evaluate(() => {
    const task = window.conversation.task;
    for (let index = 0; index < 20; index++) {
      (task.document as OnboardingDocument).data.messages[1].progress.text = `Observation ${index}: <img src=x onerror=alert(1)>`;
      window.conversation.update(task, true);
    }
  });
  await expect(progress).toHaveCount(1);
  await expect(progress).toHaveAttribute("open", "");
  await expect(progress).toContainText("Observation 19");
  await expect(progress.locator("img")).toHaveCount(0);
  await expect(input).toHaveText("Keep this unsent reply");
  expect(await page.locator("deep-chat #messages").evaluate((node) => node.scrollTop)).toBe(0);
  await page.evaluate(() => {
    const task = window.conversation.task;
    const message = (task.document as OnboardingDocument).data.messages[1];
    message.body = "Research completed. Please review the proposal.";
    message.progress.completed_at = Date.now() / 1000;
    window.conversation.update(task, true);
    window.conversation.update(task, true);
  });
  await expect(progress).toContainText("Research progress");
  await expect(progress.locator(".spinner")).toHaveCount(0);
  await expect(page.getByText("Research completed. Please review the proposal.", { exact: true })).toHaveCount(1);
  await page.evaluate(() => {
    const body = "Keep ![image](https://example.test/image) and \\literal text";
    window.conversation.chat.addMessage({ role: "user", text: body }, true);
    const task = window.conversation.task;
    (task.document as OnboardingDocument).data.messages.push({
      id: "reply", author: "operator", body, created_at: new Date().toISOString(),
    });
    window.conversation.update(task, true);
    window.conversation.update(task, true);
  });
  expect(await page.evaluate(() => window.conversation.chat.getMessages().filter((m) => m.role === "user").length)).toBe(1);
});

test("task card deletion confirms, retries the same command and waits for the provider", async ({ page }) => {
  await page.route("http://localhost/", (route) => route.fulfill({ contentType: "text/html", body: "<main></main>" }));
  await page.goto("http://localhost/");
  await page.addScriptTag({ content: renderer });
  await page.route("**/integrations/", (route) => route.fulfill({ json: [] }));
  const requests: { request_id: string; action: string }[] = [];
  await page.route("**/tasks/*", (route) => {
    const request = route.request().postDataJSON();
    expect(route.request().method()).toBe(request.action === "delete" ? "DELETE" : "POST");
    requests.push(request);
    return requests.length < 3 ? route.abort("connectionfailed") : route.fulfill({
      json: { request_id: request.request_id, state: "accepted", error_code: "" },
    });
  });
  await page.evaluate(() => {
    window.htmx = { process: () => undefined, trigger: () => undefined, remove: (node) => node.remove() };
    window.aistEnhanceSelect = () => undefined;
    const modal = document.createElement("dialog");
    const root = document.createElement("section");
    for (const name of ["poll", "receipt", "create", "bindings-button", "add-binding", "conversation", "bindings",
      "chat-host", "document", "title", "state", "connection", "fetched", "binding-results", "chat-status",
      "error", "project-name", "sessions", "binding-list", "binding-editor", "delivery"])
      root.insertAdjacentHTML("beforeend", `<div data-dast="${name}"></div>`);
    root.insertAdjacentHTML("beforeend", '<select data-dast="instance"></select>');
    Object.assign(root.dataset, { projectUrl: "/projects/0/onboarding/", integrationsUrl: "/integrations/",
      bindingsUrl: "/projects/0/bindings/", catalogUrl: "/catalog/", bindingDetailUrl: "/bindings/0/",
      taskUrl: "/tasks/00000000-0000-0000-0000-000000000001",
      receiptUrl: "/receipts/00000000-0000-0000-0000-000000000001/00000000-0000-0000-0000-000000000002" });
    modal.append(root); document.body.append(modal); modal.showModal();
    new window.AdminDastRendering.ProjectDast(root, modal);
    modal.dispatchEvent(new CustomEvent("aist:project-open", { detail: { projectId: 1, organizationId: 1, name: "Example" } }));
    root.hidden = false;
    const task: Task = {
      id: "task", provider_task_id: "remote", provider_state: "researching", provider_revision: 1,
      integration: 1, created: new Date().toISOString(), fetched_at: null, error_code: "",
      document: { contract_version: 1, descriptor_digest: "deletion", title: "API investigation", description: "",
        blocks: [{ id: "conversation", kind: "conversation", title: "Conversation", data_key: "messages" }],
        data: { messages: [] }, required_renderers: ["conversation"], actions: [{
          id: "delete", label: "Delete task", method: "DELETE", href: "/onboarding/tasks/remote", input_key: "",
          form_schema: { type: "object" }, ui_schema: {}, context: { expected_revision: 1 },
        }, {
          id: "message", label: "Send", method: "POST", href: "/onboarding/tasks/remote/messages",
          after_block: "conversation", input_key: "values",
          form_schema: { type: "object", required: ["body"], properties: { body: { type: "string" } } },
          ui_schema: { body: { "ui:widget": "textarea" } },
        }] },
    };
    document.dispatchEvent(new CustomEvent("htmx:afterRequest", { detail: {
      elt: root.querySelector('[data-dast="poll"]'), xhr: { status: 200, responseURL: "", responseText: JSON.stringify([task]) },
    } }));
  });
  const remove = page.getByRole("button", { name: "Delete onboarding task: API investigation" });
  await remove.click();
  await expect(page.getByText("Delete onboarding task?", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Keep task", exact: true }).click();
  expect(requests).toHaveLength(0);
  const input = page.locator('deep-chat [contenteditable="true"]');
  await input.fill("Check the staging API");
  await input.press("Enter");
  await expect.poll(() => requests.length).toBe(1);
  await expect(page.getByRole("button", { name: "Retry delivery", exact: true })).toHaveCount(1);
  await remove.click();
  await page.getByRole("button", { name: "Stop and delete", exact: true }).click();
  await expect(page.getByText("Deleting…", { exact: true })).toBeVisible();
  await expect(remove).toBeDisabled();
  await expect(page.getByRole("button", { name: "Retry delivery", exact: true })).toHaveCount(2);
  await page.getByRole("button", { name: "Retry delivery", exact: true }).last().click();
  await expect.poll(() => requests.length).toBe(3);
  expect(requests[2]).toEqual(requests[1]);
  await expect(page.getByText("API investigation", { exact: true }).first()).toBeVisible();
  await page.evaluate(() => {
    document.dispatchEvent(new CustomEvent("htmx:afterRequest", { detail: {
      elt: document.querySelector('[data-dast="poll"]'), xhr: { status: 200, responseURL: "", responseText: "[]" },
    } }));
  });
  await expect(remove).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Retry delivery", exact: true })).toHaveCount(0);
  await expect(page.locator('[data-dast="title"]')).toHaveText("Target onboarding");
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
