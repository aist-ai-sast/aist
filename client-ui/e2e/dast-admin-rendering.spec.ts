import { expect, test, type Page } from "@playwright/test";
import { fileURLToPath } from "node:url";
import { build } from "vite";
import type { showSchemaForm } from "./fixtures/admin-dast-rendering";
import type { OnboardingAction, OnboardingBlock, OnboardingDocument } from "../src/lib/dastOnboarding";

declare global {
  interface Window {
    AdminDastRendering: { showSchemaForm: typeof showSchemaForm };
    schemaForm: ReturnType<typeof showSchemaForm>;
    providerExecuted?: boolean;
  }
}
let renderer: string;
let styles: string;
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
          new URL("./fixtures/admin-dast-rendering.tsx", import.meta.url),
        ),
        name: "AdminDastRendering",
        formats: ["iife"],
      },
    },
  });
  const outputs = Array.isArray(result) ? result : [result];
  const files = outputs.flatMap((output) => ("output" in output ? output.output : []));
  styles = files.map((file) => (file.type === "asset" ? String(file.source) : "")).join("\n");
  renderer = files
    .filter((output) => output.type === "chunk")
    .map((output) => output.code)
    .join("\n");
});

const TASK = "00000000-0000-0000-0000-000000000001";
const REQUEST = "00000000-0000-0000-0000-000000000002";
const conversation: OnboardingBlock = { id: "conversation", kind: "conversation", title: "Conversation", data_key: "messages", required: true, columns: {} };
const reply: OnboardingAction = {
  id: "message", label: "Send", method: "POST", href: "message", after_block: "conversation", input_key: "values", confirmation: "",
  form_schema: { type: "object", required: ["body"], properties: { body: { type: "string" } } },
  ui_schema: { body: { "ui:widget": "textarea" } },
};
const target = {
  id: 3, provider_id: "shop", display_name: "Shop", capability_revision: "capability", schema_digest: "schema", is_available: true,
  parameter_schema: { type: "object", properties: { scope: { type: "string", title: "Scope", pattern: "^/" } } },
  provider_defaults: { scope: "/v1" }, repository_keys: ["shop-api"], launch_requirements: ["repository-trigger"],
};
type Sent = { method: string; action: string; request_id: string; values: Record<string, unknown>; files: string[] };

/** The DAST tab over a scripted AIST: `document` is what the next refresh returns, `answer` decides each command. */
async function openPanel(page: Page, first: OnboardingDocument, state = "proposed") {
  const server = {
    document: first, present: true, unreadable: false, reads: 0, bindings: [] as object[], catalog: [target], sent: [] as Sent[],
    answer: (_sent: Sent): "accepted" | "lost" | string => "accepted",
    async refreshed() {
      await page.waitForResponse((response) => response.url().endsWith("/projects/1/onboarding/"));
      await page.waitForResponse((response) => response.url().endsWith("/projects/1/onboarding/"));
      await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    },
  };
  const task = () => ({ id: "task", integration: 1, provider_task_id: "remote", provider_state: state, error_code: "",
    created: "2026-01-01T00:00:00Z", fetched_at: "2026-01-01T00:00:00Z", deleting: false, binding_results: {} });
  await page.route("http://localhost/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/") return route.fulfill({ contentType: "text/html", body: `<!doctype html><style>* { box-sizing: border-box } ${styles}</style>
      <dialog id="aistProjectModal"><button data-project-tab="dast">DAST</button><form id="aist-project-edit-form"></form>
      <section id="aist-project-dast" hidden data-project-url="/projects/0/onboarding/" data-task-url="/tasks/${TASK}/"
        data-receipt-url="/receipts/${TASK}/${REQUEST}/" data-integrations-url="/organizations/0/integrations/"
        data-bindings-url="/projects/0/bindings/" data-catalog-url="/catalog/0/" data-binding-detail-url="/bindings/0/"></section></dialog>` });
    if (path === "/organizations/1/integrations/") return route.fulfill({ json: [{ id: 1, name: "DAST", integration_type: "DAST", is_active: true }] });
    if (path === "/projects/1/onboarding/") return route.fulfill({ json: server.present
      ? [{ ...task(), title: server.document.title, status: "Your decision is needed", document_version: JSON.stringify(server.document) }] : [] });
    if (path === "/tasks/task/" && request.method() === "GET") {
      server.reads += 1;
      if (server.unreadable) return route.fulfill({ status: 502, json: {} });
      return route.fulfill({ json: { ...task(), document: server.document } });
    }
    if (path === "/tasks/task/") {
      const multipart = request.headers()["content-type"].startsWith("multipart/");
      const body = request.postDataBuffer() ?? Buffer.alloc(0);
      const form = multipart ? await new Response(body, { headers: request.headers() }).formData() : undefined;
      const files = form ? [...form.values()].filter((value): value is File => typeof value !== "string") : [];
      const sent = { ...JSON.parse(form ? String(form.get("command")) : body.toString()), method: request.method(), files: files.map((file) => file.name) };
      server.sent.push(sent);
      const answer = server.answer(sent);
      if (answer === "lost") return route.abort("connectionfailed");
      return route.fulfill({ json: { request_id: sent.request_id, state: answer === "accepted" ? answer : "refused",
        error_code: answer === "accepted" ? "" : answer } });
    }
    if (path === "/catalog/1/") return route.fulfill({ json: server.catalog });
    if (path === "/bindings/7/" && request.method() === "DELETE") {
      server.bindings = [];
      return route.fulfill({ status: 204 });
    }
    if (path === "/projects/1/bindings/") {
      if (request.method() === "POST")
        server.bindings = [{ id: 7, target, readiness: { ready: true, issues: [] }, ...request.postDataJSON() }];
      return route.fulfill({ json: server.bindings });
    }
    return route.fulfill({ status: 404, json: { detail: "Not found." } });
  });
  await page.setViewportSize({ width: 1400, height: 900 });
  await page.goto("http://localhost/");
  await page.addScriptTag({ content: renderer });
  await page.evaluate(() => {
    const modal = document.querySelector("dialog")!;
    modal.showModal();
    modal.dispatchEvent(new CustomEvent("aist:project-open", { detail: { projectId: 1, organizationId: 1, name: "Example" } }));
  });
  await page.getByRole("button", { name: "DAST", exact: true }).click();
  return server;
}

function descriptor(defaults: Record<string, unknown>, digest: string, changes: Partial<OnboardingAction> = {}): OnboardingDocument {
  return {
    contract_version: 1, descriptor_digest: digest, title: "Investigation", description: "", required_renderers: ["form"],
    blocks: [], data: {},
    actions: [{
      id: "configure", label: "Update investigation settings", method: "PATCH", href: "/configure", input_key: "values",
      transport: "json", confirmation: "", context: { revision: digest }, ui_schema: {},
      form_schema: {
        type: "object",
        properties: {
          prompt: { type: "string", title: "Prompt" },
          auto_register: { type: "boolean", title: "Auto registration" },
          auto_bind: { type: "boolean", title: "Create binding" },
        },
        default: defaults,
      },
      ...changes,
    }],
  };
}

function proposal(): OnboardingDocument {
  const block = (id: string, kind: string, tab: string, title = "", columns: OnboardingBlock["columns"] = []): OnboardingBlock =>
    ({ id, kind, tab, title, data_key: id, required: true, columns });
  return {
    contract_version: 1, descriptor_digest: "proposal", title: "example", status: "Your decision is needed", description: "", required_renderers: [],
    blocks: [
      block("stages", "stages", "", "Progress"), conversation,
      block("target", "facts", "Overview", "example"), block("attention", "points", "Overview", "Check before approving"),
      { ...block("checks", "checks", "Checks", "", [
        { key: "asset", label: "Component" }, { key: "title", label: "What it looks for" }, { key: "scope", label: "Scope" },
      ]), count: 40 },
      block("files", "files", "Files"),
    ],
    data: {
      stages: [{ title: "Research", detail: "", state: "done" }, { title: "Your review", detail: "Your decision is needed", state: "active" }],
      messages: [{ id: "one", author: "dast", body: "Please review.", created_at: "2026-01-01T00:00:00Z" }],
      target: { description: "<img src=x onerror=window.providerExecuted=true>",
        items: [{ icon: "stands", title: "Runs on", value: "test", detail: "No production stand" }] },
      attention: [{ title: "Fixtures were never run", detail: "The first scan is also their first use.", importance: "decision" }],
      checks: Array.from({ length: 40 }, (_, index) => ({ asset: index % 2 ? "api" : "web", title: `Finds weakness ${index}`, scope: { path: `/v1/${index}` } })),
      files: [{ target: "example", name: "target.yaml", change: "changed", before: "limit: 1\n", after: "limit: 2\n" }],
    },
    actions: [reply, {
      id: "approve", label: "Approve and publish", method: "POST", href: "approve", input_key: "", prominent: true,
      confirmation: "I approve publishing example with 40 checks.", form_schema: { type: "object" }, ui_schema: {}, context: { expected_revision: 1 },
    }],
  };
}

test("the proposal is read by tabs and an update keeps the reader where they were", async ({ page }) => {
  const server = await openPanel(page, proposal());
  await page.setViewportSize({ width: 1400, height: 600 });
  await expect(page.getByText("No production stand")).toBeVisible();
  await expect(page.getByText("Fixtures were never run")).toBeVisible();
  await expect(page.getByText("<img src=x", { exact: false })).toBeVisible();
  await expect(page.locator(".dast-stages").getByText("Your decision is needed")).toBeVisible();
  const approve = page.getByRole("button", { name: "Approve and publish" });
  await expect(approve).toBeDisabled();

  await page.getByRole("tab", { name: "Checks 40" }).click();
  await page.getByRole("searchbox").fill("weakness 3");
  const rows = page.locator(".ant-table-tbody > tr.ant-table-row");
  await expect(rows).toHaveCount(11);
  await rows.first().click();
  await expect(page.getByText("/v1/3", { exact: true })).toBeVisible();
  const reader = page.locator(".dast-tabs > .ant-tabs-content-holder");
  await reader.evaluate((node) => { node.scrollTop = 200; });
  const position = await reader.evaluate((node) => node.scrollTop);
  expect(position).toBeGreaterThan(0);
  const { reads } = server;
  await server.refreshed();
  expect(server.reads).toBe(reads);

  server.document = structuredClone(server.document);
  (server.document.data.messages as object[]).push({ id: "two", author: "dast", body: "One more note.", created_at: "2026-01-01T00:01:00Z" });
  await expect(page.locator("deep-chat")).toContainText("One more note.");
  await expect(page.getByRole("searchbox")).toHaveValue("weakness 3");
  await expect(page.getByText("/v1/3", { exact: true })).toBeVisible();
  expect(await reader.evaluate((node) => node.scrollTop)).toBe(position);
  expect(await page.evaluate(() => window.providerExecuted ?? false)).toBe(false);

  await expect(approve).toBeVisible();
  await page.getByRole("checkbox", { name: "I approve publishing example with 40 checks." }).check();
  // An approval given for one revision must not carry over to the next.
  server.document = { ...structuredClone(server.document), descriptor_digest: "next" };
  await expect(approve).toBeDisabled();
  await page.getByRole("checkbox", { name: "I approve publishing example with 40 checks." }).check();
  await approve.click();
  await expect.poll(() => server.sent.map((sent) => sent.action)).toEqual(["approve"]);
});

test("the review fills the window, and the chat can be hidden or take its place", async ({ page }) => {
  await openPanel(page, proposal());
  const chat = page.locator(".dast-chat-column");
  const review = page.locator(".dast-proposal");
  await expect(chat).toBeVisible();
  await expect(page.locator(".dast-session small")).toHaveText("Your decision is needed");
  await expect(page.locator('[data-dast="state"]')).toHaveCount(0);
  expect(await page.locator("#aistProjectModal").boundingBox()).toEqual({ x: 0, y: 0, width: 1400, height: 900 });
  const width = async (part: typeof chat) => Math.round((await part.boundingBox())?.width ?? 0);
  expect(await width(review)).toBeGreaterThan(1.8 * await width(chat));

  await page.getByRole("button", { name: "Hide the chat" }).click();
  await expect.poll(() => width(review)).toBeGreaterThan(1150);
  await page.getByRole("button", { name: "Show chat" }).click();
  await page.getByRole("button", { name: "Expand the chat" }).click();
  await expect.poll(() => width(chat)).toBeGreaterThan(1150);
  await page.getByRole("button", { name: "Back to the proposal" }).click();
  await expect(page.getByRole("button", { name: "Approve and publish" })).toBeInViewport();
});

test("a stopped publication names its reason and a document of an unknown kind asks for an update", async ({ page }) => {
  const document = proposal();
  document.blocks.push({ id: "problem", kind: "notice", title: "The publication did not finish", data_key: "problem", required: true, columns: {} });
  document.data.problem = { level: "error", reason: "The repository refused the push.", done: "Nothing is published.", next: "Retry." };
  const server = await openPanel(page, document);
  const notice = page.getByRole("alert").filter({ hasText: "The repository refused the push" });
  await expect(notice).toContainText("Retry");
  expect((await notice.boundingBox())!.height).toBeLessThan(45);
  server.document = { ...structuredClone(document), required_renderers: ["hologram"] };
  await expect(page.getByText("Update AIST to use this provider document: hologram")).toBeVisible();
  await expect(page.getByRole("checkbox", { name: "I approve publishing", exact: false })).toBeDisabled();
});

test("research progress updates in place, preserves reading position and keeps provider text inert", async ({ page }) => {
  const step = (index: number) => ({ at: 1767225600 + index, text: `Observation ${index}: <img src=x onerror=alert(1)>`, actions: 2, latest_action: "Read the API" });
  const document: OnboardingDocument = {
    contract_version: 1, descriptor_digest: "progress", title: "Research", description: "", required_renderers: ["conversation"],
    blocks: [conversation], actions: [reply],
    data: { messages: [
      { id: "history", author: "dast", body: "Existing research.\n\n".repeat(60), created_at: "2026-01-01T00:00:00Z" },
      { id: "turn", author: "dast", body: "", created_at: "2026-01-01T00:00:00Z", progress: { text: "", steps: [step(0)], completed_at: null } },
    ] },
  };
  const server = await openPanel(page, document);
  const progress = page.locator("deep-chat details.dast-research");
  await expect(progress).toHaveCount(1);
  await progress.locator("summary").click();
  const input = page.locator('deep-chat [contenteditable="true"]');
  await input.fill("Keep this unsent reply");
  const messages = page.locator("deep-chat #messages");
  await messages.evaluate((node) => { node.scrollTop = 0; });
  const change = (edit: (message: Record<string, never> & { progress: object; body: string }) => void) => {
    server.document = structuredClone(server.document);
    edit((server.document.data.messages as never[])[1]);
  };
  change((message) => { message.progress = { text: "", steps: [step(0), step(1)], completed_at: null }; });
  await expect(progress).toContainText("Observation 1");
  await expect(progress).toContainText("0:01 · 2 actions · Read the API");
  await expect(progress).toHaveAttribute("open", "");
  await expect(progress.locator("img")).toHaveCount(0);
  await expect(input).toHaveText("Keep this unsent reply");
  expect(await messages.evaluate((node) => node.scrollTop)).toBe(0);
  change((message) => {
    message.body = "Research completed. Please review the proposal.";
    // What DAST sent before it reported steps.
    message.progress = { text: "Inspecting the repository", completed_at: 1767225700 };
  });
  await expect(progress).toContainText("Research progress · 1:40");
  await expect(progress).toContainText("Inspecting the repository");
  await expect(progress.locator(".spinner")).toHaveCount(0);
  await expect(page.getByText("Research completed. Please review the proposal.", { exact: true })).toHaveCount(1);

  const body = "Keep ![image](https://example.test/image) and \\literal text";
  await input.fill(body);
  await input.press("Enter");
  await expect.poll(() => server.sent.map((sent) => sent.values)).toEqual([{ body }]);
  server.document = structuredClone(server.document);
  (server.document.data.messages as object[]).push({ id: "reply", author: "operator", body, created_at: "2026-01-01T00:02:00Z" });
  await server.refreshed();
  await expect(page.locator("deep-chat .user-message-text")).toHaveCount(1);
});

test("work is stopped from the chat, and the correction is asked for and sent there", async ({ page }) => {
  const stop: OnboardingAction = {
    id: "halt", label: "Stop", method: "POST", href: "stop", after_block: "conversation", input_key: "", confirmation: "",
    form_schema: { type: "object", additionalProperties: false }, ui_schema: {},
  };
  const turn = { id: "turn", author: "dast", body: "", created_at: "2026-01-01T00:00:00Z",
    progress: { text: "Reading", steps: [], completed_at: null as number | null } };
  const document: OnboardingDocument = {
    contract_version: 1, descriptor_digest: "working", title: "Research", status: "DAST is working", description: "", required_renderers: [],
    blocks: [conversation], actions: [reply, stop], data: { messages: [turn] },
  };
  const server = await openPanel(page, document);
  const button = page.locator("deep-chat").getByRole("button", { name: "Stop", exact: true });
  const input = page.locator('deep-chat [contenteditable="true"]');
  await input.fill("Skip the admin console");
  await expect(button).toBeVisible();
  const [field, own, send] = await Promise.all([
    page.locator("deep-chat #text-input-container").boundingBox(), button.boundingBox(),
    page.locator("deep-chat .input-button-svg").last().boundingBox(),
  ]);
  expect(own!.x).toBeGreaterThan(field!.x);
  expect(own!.x + own!.width).toBeLessThanOrEqual(send!.x);
  expect(own!.y + own!.height).toBeLessThanOrEqual(field!.y + field!.height);
  server.answer = () => "ACTION_UNAVAILABLE";
  await button.click();
  await expect(page.getByText("DAST no longer offers this action.").first()).toBeVisible();
  await expect(button).toBeEnabled();
  server.answer = () => "accepted";
  await button.click();
  await expect.poll(() => server.sent.map((sent) => [sent.action, sent.values])).toEqual([["halt", {}], ["halt", {}]]);

  server.document = {
    ...document, descriptor_digest: "stopped", status: "Waiting for you",
    actions: [{ ...reply, ui_schema: { body: { "ui:widget": "textarea", "ui:placeholder": "What should DAST do instead?" } } }],
    data: { messages: [{ ...turn, stopped: true, body: "**DAST is waiting for you.**", progress: { ...turn.progress, completed_at: 1767225852 } }] },
  };
  await expect(page.locator("deep-chat details.dast-research")).toContainText("Stopped · 4:12");
  // The site's theme, which defines the colour, is not part of this page.
  await page.addStyleTag({ content: ":root { --color-border-strong: rgb(1, 2, 3) }" });
  await expect(page.locator("deep-chat .message-bubble", { hasText: "DAST is waiting for you." })).toHaveCSS("border-top-color", "rgb(1, 2, 3)");
  await expect(button).toBeHidden();
  await expect(input).toHaveText("Skip the admin console");
  await expect(input).toHaveAccessibleName("What should DAST do instead?");
  await input.press("Enter");
  await expect.poll(() => server.sent[server.sent.length - 1].values).toEqual({ body: "Skip the admin console" });
});

test("a failed document read keeps what the operator typed and the file they chose", async ({ page }) => {
  const document = proposal();
  document.actions.push({
    id: "attach", label: "Attach a resource", method: "POST", href: "attach", transport: "file", file_name_field: "name", confirmation: "",
    after_block: "conversation", form_schema: { type: "object", properties: { name } }, ui_schema: {},
  });
  const server = await openPanel(page, document);
  const input = page.locator('deep-chat [contenteditable="true"]');
  await input.fill("My unsent reply");
  await page.locator("deep-chat").getByRole("button", { name: "Attach a resource" }).click();
  const dialog = page.locator(".ant-modal");
  await dialog.locator('input[type="file"]').setInputFiles({ name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("notes") });
  server.unreadable = true;
  server.document = structuredClone(document);
  server.document.title = "example, updated";
  await expect(page.getByText("Connection interrupted · input retained")).toBeVisible();
  server.unreadable = false;
  await expect(page.getByText("Connected to AIST")).toBeVisible();
  await expect(input).toHaveText("My unsent reply");
  await expect(dialog.getByLabel("File name", { exact: true })).toHaveValue("notes.txt");

  // An upload DAST withdraws and offers again later does not open by itself.
  server.document = proposal();
  await expect(dialog).toHaveCount(0);
  server.document = structuredClone(document);
  await expect(page.getByRole("button", { name: "Attach a resource" }).first()).toBeVisible();
  await expect(dialog).toHaveCount(0);
});

test("a block DAST sends in another shape does not take the conversation down", async ({ page }) => {
  const document = proposal();
  document.data.target = { description: "Example", items: [{ icon: "stands", title: { nested: true }, value: "test", detail: "" }] };
  document.data.attention = null;
  const server = await openPanel(page, document);
  await expect(page.getByText("example could not be displayed")).toBeVisible();
  await expect(page.getByRole("tab", { name: "Checks 40" })).toBeVisible();
  await expect(page.locator("deep-chat")).toContainText("Please review.");
  server.document = proposal();
  await expect(page.getByText("No production stand")).toBeVisible();
  await expect(page.getByText("could not be displayed")).toHaveCount(0);
});

test("a proposal from a DAST that places nothing is still reviewed and approved beside the chat", async ({ page }) => {
  const document = { ...proposal(), status: "" };
  document.blocks = document.blocks.filter((block) => block.kind !== "stages").map((block) => ({ ...block, tab: "" }));
  document.actions = document.actions.map((action) => ({ ...action, prominent: false }));
  await openPanel(page, document);
  await expect(page.getByText("Fixtures were never run")).toBeVisible();
  await expect(page.getByRole("checkbox", { name: /^I approve publishing/ })).toBeVisible();
  await expect(page.locator("deep-chat")).toBeVisible();
});

test("editing another binding replaces the one that was open", async ({ page }) => {
  const server = await openPanel(page, proposal());
  const other = { ...target, id: 4, provider_id: "desk", display_name: "Desk" };
  const bound = (id: number, item: typeof target, scope: string) => ({ id, target: item, enabled: true, source_repo_key: "shop-api",
    parameter_snapshot: { scope }, readiness: { ready: true, issues: [] } });
  server.catalog = [target, other];
  server.bindings = [bound(7, target, "/shop"), bound(8, other, "/desk")];
  await page.getByRole("button", { name: "Project bindings" }).click();
  const scope = page.getByLabel("Scope", { exact: true });
  await page.locator(".dast-binding").filter({ hasText: "Shop" }).getByRole("button", { name: "Edit binding" }).click();
  await expect(scope).toHaveValue("/shop");
  await page.locator(".dast-binding").filter({ hasText: "Desk" }).getByRole("button", { name: "Edit binding" }).click();
  await expect(scope).toHaveValue("/desk");
  await page.getByRole("button", { name: "Save binding" }).click();
  await expect(scope).toHaveCount(0);
  expect(server.bindings).toMatchObject([{ target_id: 4, parameter_snapshot: { scope: "/desk" } }]);
});

test("a target is bound to the project, corrected before saving, and unbound", async ({ page }) => {
  const server = await openPanel(page, proposal());
  await page.getByRole("button", { name: "Project bindings" }).click();
  await expect(page.getByText("No targets bound to this project yet.")).toBeVisible();
  await page.getByRole("button", { name: "Bind existing target" }).click();
  const scope = page.getByLabel("Scope", { exact: true });
  await expect(scope).toHaveValue("/v1");
  await scope.fill("v2");
  await page.getByRole("button", { name: "Save binding" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Scope" }).first()).toBeVisible();
  expect(server.bindings).toEqual([]);
  await scope.fill("/v2");
  await scope.press("Enter");
  const binding = page.locator(".dast-binding").filter({ hasText: "Shop" });
  await expect(binding).toContainText("Ready to launch");
  expect(server.bindings).toMatchObject([{
    target_id: 3, capability_revision: "capability", schema_digest: "schema", source_repo_key: "shop-api", enabled: true,
    parameter_snapshot: { scope: "/v2" },
  }]);
  await binding.getByRole("button", { name: "Remove binding" }).click();
  await page.keyboard.press("Escape");
  await expect(page.locator("dialog")).toBeVisible();
  await binding.getByRole("button", { name: "Remove binding" }).click();
  await page.locator(".ant-modal").getByRole("button", { name: "Remove binding" }).click();
  await expect(page.getByText("No targets bound to this project yet.")).toBeVisible();
});

test("task card deletion confirms, retries the same command and waits for the provider", async ({ page }) => {
  const server = await openPanel(page, {
    contract_version: 1, descriptor_digest: "deletion", title: "API investigation", description: "", required_renderers: ["conversation"],
    blocks: [conversation], data: { messages: [] }, actions: [reply, {
      id: "delete", label: "Delete task", method: "DELETE", href: "/onboarding/tasks/remote", input_key: "", confirmation: "",
      form_schema: { type: "object" }, ui_schema: {}, context: { expected_revision: 1 },
    }],
  }, "researching");
  server.answer = () => server.sent.length < 3 ? "lost" : "accepted";
  const remove = page.getByRole("button", { name: "Delete onboarding task: API investigation" });
  await remove.click();
  await page.getByRole("button", { name: "Keep task", exact: true }).click();
  expect(server.sent).toEqual([]);
  const input = page.locator('deep-chat [contenteditable="true"]');
  await input.fill("Check the staging API");
  await input.press("Enter");
  const retry = page.getByRole("button", { name: "Retry delivery", exact: true });
  await expect(retry).toHaveCount(1);
  await remove.click();
  await page.getByRole("button", { name: "Delete task", exact: true }).click();
  await expect(page.getByText("Deleting…", { exact: true })).toBeVisible();
  await expect(remove).toBeDisabled();
  await expect(retry).toHaveCount(2);
  await retry.last().click();
  await expect.poll(() => server.sent.length).toBe(3);
  expect(server.sent[2]).toEqual(server.sent[1]);
  expect(server.sent.map((sent) => sent.method)).toEqual(["POST", "DELETE", "DELETE"]);
  server.present = false;
  await expect(remove).toHaveCount(0);
  await expect(retry).toHaveCount(0);
  await expect(page.getByText("Open a conversation or add a new target.")).toBeVisible();
});

test.describe("schema fields", () => {
test.beforeEach(async ({ page }) => {
  await page.setContent('<main id="form"></main>');
  await page.addScriptTag({ content: renderer });
});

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
      window.schemaForm = window.AdminDastRendering.showSchemaForm(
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
      return window.schemaForm.value();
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
    window.schemaForm = window.AdminDastRendering.showSchemaForm(document.getElementById("form")!, {
      type: "object", properties: {
        [key]: { type: "string" },
        titled: { type: "string", title: key, description: key },
        nested: { type: "object", properties: { [key]: { type: "string" } } },
        additional: { type: "object", additionalProperties: { type: "string" } },
        rows: { type: "array", items: { type: "object", properties: { [key]: { type: "string" } } } },
      }, default: values,
    });
    await new Promise(resolve => requestAnimationFrame(resolve));
    return window.schemaForm.value();
  }, { key, values });
  await expect(page.locator("#form")).toContainText(key);
  await expect(page.locator("#form img, #form script, #form iframe")).toHaveCount(0);
  expect(await page.evaluate(() => window.providerExecuted ?? false)).toBe(false);
  expect(requests).toEqual([]);
  expect(result).toEqual(values);
});

test("admin array controls have visible icons and validation uses field labels", async ({ page }) => {
  await page.evaluate(async () => {
    window.schemaForm = window.AdminDastRendering.showSchemaForm(document.getElementById("form")!, {
      type: "object", required: ["investigation"], properties: {
        investigation: { type: "string", title: "What should DAST investigate?" },
        resource_refs: { type: "array", title: "Resources", items: { type: "string", title: "Resource reference" } },
      },
    });
  });
  const add = page.getByRole("button", { name: /add/i });
  await expect(add).toBeVisible();
  await expect(add.locator("svg")).toBeVisible();
  await add.click();
  await page.getByLabel("Resource reference").fill("resource:uploaded-1");
  expect(await page.evaluate(() => window.schemaForm.value())).toMatchObject({ resource_refs: ["resource:uploaded-1"] });
  const messages = await page.evaluate(() => window.schemaForm.messages());
  expect(messages.join(" ")).toContain("What should DAST investigate?");
  expect(messages.join(" ")).not.toMatch(/must have required property|\.resource_refs/);
});
});

test("refresh adopts provider settings and preserves only operator-edited fields", async ({ page }) => {
  const server = await openPanel(page, descriptor({ prompt: "Original", auto_register: true, auto_bind: true }, "one"));
  await expect(page.getByLabel("Auto registration")).toBeChecked();
  server.document = descriptor({ prompt: "Original", auto_register: false, auto_bind: true }, "two");
  await expect(page.getByLabel("Auto registration")).not.toBeChecked();
  await page.getByLabel("Prompt").fill("My unsent instructions");
  server.document = descriptor({ prompt: "Original", auto_register: false, auto_bind: false }, "three");
  await expect(page.getByLabel("Create binding")).not.toBeChecked();
  await expect(page.getByLabel("Prompt")).toHaveValue("My unsent instructions");
  await page.getByRole("button", { name: "Update investigation settings", exact: true }).click();
  await expect.poll(() => server.sent.map((sent) => sent.values)).toEqual([
    { prompt: "My unsent instructions", auto_register: false, auto_bind: false },
  ]);
});

test("concurrent changes to an edited field require a visible operator decision", async ({ page }) => {
  const server = await openPanel(page, descriptor({ prompt: "Original", auto_register: true, auto_bind: true }, "one"));
  await page.getByLabel("Prompt").fill("My unsent instructions");
  server.document = descriptor({ prompt: "Other operator instructions", auto_register: false, auto_bind: true }, "two");
  await expect(page.getByText("DAST changed a field you edited.", { exact: false })).toBeVisible();
  const submit = page.getByRole("button", { name: "Update investigation settings", exact: true });
  await expect(submit).toBeDisabled();
  await page.getByRole("button", { name: "Keep my edited fields" }).click();
  await expect(page.getByLabel("Prompt")).toHaveValue("My unsent instructions");
  await expect(page.getByLabel("Auto registration")).not.toBeChecked();
  await submit.click();
  await expect.poll(() => server.sent.map((sent) => sent.values)).toEqual([
    { prompt: "My unsent instructions", auto_register: false, auto_bind: true },
  ]);
});

const kind = { type: "string" as const, title: "Resource type",
  oneOf: [{ const: "provider-document", title: "Document" }, { const: "provider-access", title: "Access" }] };
const name = { type: "string" as const, title: "File name", minLength: 1 };

test("an upload survives a provider form refresh and a refusal without retaining old confirmation", async ({ page }) => {
  const document = descriptor({}, "upload-v1", {
    label: "Attach a resource", transport: "file", file_name_field: "name", confirmation: "Confirm this upload", after_block: "conversation",
    form_schema: { type: "object", required: ["kind", "name"], properties: { kind, name } },
  });
  document.blocks = [conversation];
  document.data = { messages: [] };
  const server = await openPanel(page, document);
  server.answer = () => server.sent.length === 1 ? "The file was refused" : "accepted";
  await page.locator("deep-chat").getByRole("button", { name: "Attach a resource" }).click();
  const dialog = page.locator(".ant-modal");
  await expect(dialog.getByText("Drag a file here or click to choose")).toBeVisible();
  await dialog.getByText("Access", { exact: true }).click();
  await dialog.locator('input[type="file"]').setInputFiles({ name: "access.json", mimeType: "application/json", buffer: Buffer.from("{}") });
  const confirm = dialog.getByLabel("Confirm this upload", { exact: true });
  await confirm.check();
  expect(server.sent).toEqual([]);
  server.document = structuredClone(document);
  server.document.descriptor_digest = "upload-v2";
  server.document.actions[0].form_schema.properties!.note = { type: "string", title: "Operator note" };
  await expect(confirm).not.toBeChecked();
  await expect(dialog.getByLabel("File name", { exact: true })).toHaveValue("access.json");
  await expect(dialog.getByRole("radio", { name: "Access", exact: true })).toBeChecked();
  const attach = dialog.getByRole("button", { name: "Attach a resource", exact: true });
  await confirm.check();
  await attach.click();
  await expect(dialog).toContainText("The file was refused");
  await expect(dialog.getByLabel("File name", { exact: true })).toHaveValue("access.json");
  await attach.click();
  await expect(dialog).not.toBeVisible();
  const sent = { files: ["access.json"], values: { kind: "provider-access", name: "access.json" } };
  expect(server.sent).toMatchObject([sent, sent]);
  expect(server.sent[1].request_id).not.toBe(server.sent[0].request_id);
});

test("text typed and then cleared in an upload is sent as empty text", async ({ page }) => {
  const document = descriptor({}, "upload-text", {
    label: "Attach a resource", transport: "file", file_name_field: "name", after_block: "conversation",
    form_schema: { type: "object", required: ["name", "message", "source", "build"], properties: {
      name,
      message: { type: "string", title: "Message", default: "" },
      source: { type: "string", title: "Source", default: "" },
      build: { type: "object", title: "Build", required: ["label"], properties: { label: { type: "string", title: "Label", default: "" } } },
      path: { type: "string", title: "Path", pattern: "^/" },
    } },
    ui_schema: { message: { "ui:widget": "textarea" } },
  });
  document.blocks = [conversation];
  document.data = { messages: [] };
  const server = await openPanel(page, document);
  await page.locator("deep-chat").getByRole("button", { name: "Attach a resource" }).click();
  const dialog = page.locator(".ant-modal");
  await dialog.locator('input[type="file"]').setInputFiles({ name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("notes") });
  await dialog.getByText("Additional options").click();
  for (const label of ["Message", "Source", "Label", "Path"]) {
    const field = dialog.getByLabel(label, { exact: true });
    await field.fill("A thought");
    await field.fill("");
  }
  await dialog.getByRole("button", { name: "Attach a resource", exact: true }).click();
  await expect(dialog).not.toBeVisible();
  expect(server.sent.map((sent) => sent.values)).toEqual([{ name: "notes.txt", message: "", source: "", build: { label: "" } }]);
  expect(server.sent[0].files).toEqual(["notes.txt"]);
});

test("initial attachments preserve edited fields through refresh, removal and one submission", async ({ page }) => {
  const document = descriptor({}, "initial-one", {
    label: "Start investigation", transport: "multipart",
    file_input: { field: "materials", label: "Add attachment", file_name_field: "name" },
    form_schema: { type: "object", properties: {
      target: { type: "string", title: "Target address", default: "" },
      materials: { type: "array", items: { type: "object", required: ["name"], properties: { name } } },
    } },
  });
  const server = await openPanel(page, document);
  const target = page.getByLabel("Target address", { exact: true });
  await target.fill("https://example.test");
  for (const file of ["notes.txt", "access.json"]) {
    await page.getByRole("button", { name: "Add attachment", exact: true }).click();
    const dialog = page.locator(".ant-modal");
    await dialog.locator('input[type="file"]').setInputFiles({ name: file, mimeType: "text/plain", buffer: Buffer.from(file) });
    await dialog.getByRole("button", { name: "Add attachment", exact: true }).click();
    await expect(dialog).not.toBeVisible();
    await expect(target).toHaveValue("https://example.test");
  }
  server.document = structuredClone(document);
  server.document.descriptor_digest = "initial-two";
  server.document.actions[0].form_schema.properties!.new_option = { type: "boolean", title: "New option", default: true };
  await expect(page.getByLabel("New option")).toBeChecked();
  await expect(target).toHaveValue("https://example.test");
  await page.locator(".dast-action .ant-upload-list-item").filter({ hasText: "notes.txt" })
    .getByRole("button", { name: "delete" }).click();
  expect(server.sent).toEqual([]);
  await page.getByRole("button", { name: "Start investigation", exact: true }).click();
  await expect.poll(() => server.sent).toMatchObject([{
    values: { target: "https://example.test", new_option: true, materials: [{ name: "access.json" }] }, files: ["access.json"],
  }]);
});
