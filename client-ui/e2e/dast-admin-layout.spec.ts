import { expect, test } from "@playwright/test";
import { loginByApi } from "./support";
import type { OnboardingTask } from "../src/lib/dastOnboarding";

const task: OnboardingTask = {
  id: "10000000-0000-4000-8000-000000000001",
  integration: 1,
  provider_state: "Waiting for input",
  provider_task_id: "remote",
  deleting: false,
  error_code: "",
  created: "2026-01-01T00:00:00Z",
  fetched_at: "2026-01-01T00:01:00Z",
  document: {
    contract_version: 1,
    descriptor_digest: "layout-fixture",
    title: "API investigation",
    description: "",
    required_renderers: ["conversation", "form", "file"],
    blocks: [
      {
        id: "conversation",
        kind: "conversation",
        title: "Conversation",
        data_key: "messages",
        required: true,
        columns: {},
      },
    ],
    data: {
      messages: [
        {
          id: "first",
          author: "assistant",
          body: "Attach the API specification or supply access details to continue.",
          created_at: "2026-01-01T00:01:00Z",
        },
      ],
    },
    actions: [
      {
        id: "reply",
        label: "Send message",
        method: "POST",
        href: "reply",
        after_block: "conversation",
        confirmation: "",
        input_key: "values",
        form_schema: {
          type: "object",
          required: ["message"],
          properties: { message: { type: "string", title: "Message" } },
        },
        ui_schema: { message: { "ui:widget": "textarea" } },
      },
      {
        id: "attach",
        label: "Attach a resource",
        method: "POST",
        href: "attach",
        confirmation: "",
        input_key: "values",
        transport: "file",
        file_name_field: "name",
        form_schema: {
          type: "object",
          required: ["kind", "name"],
          properties: {
            kind: {
              type: "string",
              title: "Resource type",
              oneOf: [
                { const: "provider-document", title: "Document" },
                { const: "provider-access", title: "Access" },
              ],
            },
            name: { type: "string", title: "File name", minLength: 1 },
            provenance: { type: "string", title: "Provenance" },
          },
        },
        ui_schema: {},
      },
    ],
  },
};

for (const width of [1440, 390]) {
  test(`conversation and file picker fit the real project dialog at ${width}px`, async ({
    page,
  }) => {
    await loginByApi(page);
    await page.setViewportSize({ width, height: 1000 });
    await page.route(
      "**/aist-admin/api/v2/aist/organizations/*/integrations/",
      (route) =>
        route.fulfill({
          json: [
            {
              id: 1,
              name: "Test provider",
              integration_type: "DAST",
              is_active: true,
            },
          ],
        }),
    );
    await page.route(
      "**/aist-admin/api/v2/aist/projects/*/dast-onboarding/",
      (route) => route.fulfill({ json: [{ ...task, title: task.document.title, status: null, document_version: "layout" }] }),
    );
    await page.route(
      `**/aist-admin/api/v2/aist/dast-onboarding/${task.id}/`,
      (route) => route.fulfill({ json: task }),
    );
    await page.route(
      "**/aist-admin/api/v2/aist/projects/*/dast-bindings/",
      (route) => route.fulfill({ json: [] }),
    );
    await page.goto("/aist-admin/aist/projects/");
    await page.locator(".aist-project-edit-btn").first().click();
    await page.locator('[data-project-tab="dast"]').click();
    const project = page.locator("#aistProjectModal");
    await expect(project.locator(".dast-messages")).toContainText(
      "Attach the API specification",
    );
    await expect(
      project.locator(".dast-reply textarea"),
    ).toBeVisible();
    await project
      .locator(".dast-reply textarea")
      .fill("Continue with the public API");
    for (const part of [".dast-messages", ".dast-reply"]) {
      const fit = await project.locator(part).evaluate((element) => {
        const box = element.getBoundingClientRect();
        return { left: box.left, right: box.right, overflow: element.scrollWidth - element.clientWidth };
      });
      expect(fit.left).toBeGreaterThanOrEqual(0);
      expect(fit.right).toBeLessThanOrEqual(width);
      expect(fit.overflow).toBeLessThanOrEqual(1);
    }
    await project.screenshot({
      path: test.info().outputPath(`production-conversation-${width}.png`),
    });
    await project
      .locator(".dast-reply")
      .getByRole("button", { name: "Attach a resource", exact: true })
      .click();
    const upload = project.locator(".ant-modal");
    await expect(upload).toBeVisible();
    await upload.getByText("Access", { exact: true }).click();
    await upload
      .locator('input[type="file"]')
      .setInputFiles({
        name: "access.json",
        mimeType: "application/json",
        buffer: Buffer.from("{}"),
      });
    await expect(upload.getByLabel("File name", { exact: true })).toHaveValue(
      "access.json",
    );
    const bounds = await upload.evaluate((element) => {
      const box = element.getBoundingClientRect();
      return {
        left: box.left,
        right: box.right,
        scroll: element.scrollWidth,
        width: element.clientWidth,
      };
    });
    expect(bounds.left).toBeGreaterThanOrEqual(0);
    expect(bounds.right).toBeLessThanOrEqual(width);
    expect(bounds.scroll).toBeLessThanOrEqual(bounds.width + 1);
    await upload.screenshot({
      path: test.info().outputPath(`production-upload-${width}.png`),
    });
    await page.keyboard.press("Escape");
    await expect(upload).not.toBeVisible();
    await expect(project).toBeVisible();
    await expect(
      project.locator(".dast-reply textarea"),
    ).toHaveValue("Continue with the public API");
  });
}
