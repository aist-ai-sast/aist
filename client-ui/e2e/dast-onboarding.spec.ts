import { expect, test, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { loginByApi } from "./support";

const projectName = process.env.PLAYWRIGHT_DAST_PROJECT;
test.use({
  actionTimeout: 15_000,
  screenshot: "only-on-failure",
  trace: "retain-on-failure",
});

/** The task in view; the others stay mounted behind it. */
const task = (page: Page) => page.locator(".dast-task:visible");

async function attachResource(page: Page, kind: string, file: { name: string; mimeType: string; buffer: Buffer }) {
  await task(page).locator("deep-chat").getByRole("button", { name: "Attach a resource" }).click();
  const dialog = page.locator(".ant-modal");
  await dialog.getByText(kind, { exact: true }).click();
  await dialog.locator('input[type="file"]').setInputFiles(file);
  await dialog.getByRole("button", { name: "Attach a resource", exact: true }).click();
  await task(page).getByRole("tab", { name: /^Materials/ }).click({ timeout: 30_000 });
  await expect(task(page).getByRole("row").filter({ hasText: file.name })).toBeVisible();
}

/** The settings of an investigation, which has the chat alone in view until there is something to review. */
async function showSettings(page: Page) {
  const show = task(page).getByRole("button", { name: "Show settings" });
  if (await show.isVisible()) await show.click();
  await task(page).getByRole("tab", { name: "Settings" }).click();
}

async function openTargetForm(page: Page) {
  await loginByApi(page);
  await page.goto("/aist-admin/aist/projects/");
  await page
    .locator(`tr[data-project-name="${projectName}"] .aist-project-edit-btn`)
    .click();
  await page.locator('[data-project-tab="dast"]').click();
  const bindings = page.locator("#aist-project-dast");
  await bindings
    .getByRole("button", { name: "Add a new target" })
    .click();
  await expect(
    bindings.getByRole("button", { name: "Start investigation", exact: true }),
  ).toBeVisible({ timeout: 30_000 });
  return bindings;
}

test("continues one real DAST conversation with settings and an attachment", async ({
  page,
}) => {
  test.skip(
    !projectName,
    "Requires an isolated project connected to a real DAST gateway with targets:onboard",
  );
  test.setTimeout(120_000);
  await openTargetForm(page);
  const prompt = `Investigate the public API. Browser acceptance ${Date.now()}`;
  await task(page).getByLabel("Additional context (optional)").fill(prompt);
  await expect(
    task(page).getByLabel(
      "Register accounts using temporary email and save credentials",
    ),
  ).toBeChecked();
  await expect(
    task(page).getByLabel("Create a project binding after approval"),
  ).toBeChecked();
  await task(page)
    .getByRole("button", { name: "Start investigation", exact: true })
    .click();
  const conversation = task(page).locator("deep-chat #messages");
  await expect(conversation).toContainText(prompt, { timeout: 30_000 });
  await expect(conversation.getByText(prompt, { exact: true })).toHaveCount(1);
  await task(page)
    .locator('deep-chat [contenteditable="true"]')
    .fill("Use public endpoints until the operator supplies a test account.");
  await task(page).locator('deep-chat [contenteditable="true"]').press("Enter");
  await expect(conversation).toContainText("Use public endpoints until", {
    timeout: 30_000,
  });
  await showSettings(page);
  await expect(
    task(page).getByLabel(
      "Stop this investigation. Previously published targets remain available.",
    ),
  ).toBeEnabled({ timeout: 30_000 });
  const commandRoute = "**/aist-admin/api/v2/aist/dast-onboarding/*/";
  const requests: string[] = [];
  await page.route(commandRoute, async (route) => {
    if (route.request().method() !== "POST") {
      await route.continue();
      return;
    }
    requests.push(route.request().postDataJSON().request_id);
    if (requests.length === 1) await route.abort("connectionfailed");
    else await route.continue();
  });
  const recoveryMessage = "Retain this request until delivery is confirmed";
  await task(page)
    .locator('deep-chat [contenteditable="true"]')
    .fill(recoveryMessage);
  await task(page).locator('deep-chat [contenteditable="true"]').press("Enter");
  const retry = page.getByRole("button", { name: "Retry delivery" });
  await expect(retry).toBeVisible();
  await page.context().setOffline(true);
  await expect(task(page).locator('[data-dast="connection"]')).toContainText(
    "Connection interrupted",
    { timeout: 15_000 },
  );
  await page.context().setOffline(false);
  await expect(task(page).locator('[data-dast="connection"]')).toContainText(
    "Connected to AIST",
    { timeout: 15_000 },
  );
  await expect(retry).toBeVisible();
  await retry.click();
  await expect(page.locator('[data-dast="delivery"]')).toBeHidden();
  expect(requests).toHaveLength(2);
  expect(requests[1]).toBe(requests[0]);
  await page.unroute(commandRoute);
  await expect(
    task(page).getByLabel(
      "Stop this investigation. Previously published targets remain available.",
    ),
  ).toBeEnabled({ timeout: 30_000 });

  const draft = task(page).locator('deep-chat [contenteditable="true"]');
  await draft.fill("Keep this draft while the connection recovers");
  const sessions = page.getByRole("navigation", {
    name: "Onboarding conversations",
  });
  const selectedTitle = await sessions
    .locator('[aria-current="true"] strong')
    .innerText();
  const other = sessions.locator('.dast-session-select:not([aria-current="true"])').first();
  if (await other.count()) {
    await other.click();
    await sessions
      .getByRole("button")
      .filter({ hasText: selectedTitle })
      .click();
    await expect(draft).toHaveText(
      "Keep this draft while the connection recovers",
    );
  }

  await page.context().setOffline(true);
  await expect(task(page).locator('[data-dast="connection"]')).toContainText(
    "Connection interrupted",
    { timeout: 15_000 },
  );
  await expect(draft).toHaveText(
    "Keep this draft while the connection recovers",
  );
  await page.context().setOffline(false);
  await expect(task(page).locator('[data-dast="connection"]')).toContainText(
    "Connected to AIST",
    { timeout: 15_000 },
  );
  await expect(draft).toHaveText(
    "Keep this draft while the connection recovers",
  );
  await draft.fill("");

  const settings = task(page).locator(".dast-tabs .ant-tabs-tabpane-active .ant-collapse");
  const openSettings = async () => {
    await showSettings(page);
    await settings.getByRole("button", { name: "Update investigation settings" }).first().click();
  };
  await openSettings();
  await settings
    .getByLabel("Register accounts using temporary email and save credentials")
    .uncheck();
  await settings
    .getByLabel("Create a project binding after approval")
    .uncheck();
  await settings
    .getByRole("button", { name: "Update investigation settings", exact: true })
    .last()
    .click();
  await expect(conversation).toContainText("Investigation settings updated", {
    timeout: 30_000,
  });
  await expect(
    settings.getByLabel(
      "Register accounts using temporary email and save credentials",
    ),
  ).not.toBeChecked();
  await expect(
    settings.getByLabel("Create a project binding after approval"),
  ).not.toBeChecked();

  await attachResource(page, "Documentation", {
    name: "api-notes.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("Public API description for browser acceptance"),
  });

  await page.reload();
  await page
    .locator(`tr[data-project-name="${projectName}"] .aist-project-edit-btn`)
    .click();
  await page.locator('[data-project-tab="dast"]').click();
  const conversations = page.getByRole("navigation", {
    name: "Onboarding conversations",
  });
  await conversations.getByRole("button").first().click();
  await expect(conversation).toContainText(prompt);
  await expect(conversation).toContainText("Use public endpoints until");
  await expect(
    conversation.getByText(recoveryMessage, { exact: true }),
  ).toHaveCount(1);
  await openSettings();
  await expect(
    settings.getByLabel(
      "Register accounts using temporary email and save credentials",
    ),
  ).not.toBeChecked();
  await expect(
    settings.getByLabel("Create a project binding after approval"),
  ).not.toBeChecked();
  await page.locator("#aistProjectModal").screenshot({
    path: "test-results/dast-onboarding-dialog.png",
  });
  await page.setViewportSize({ width: 390, height: 844 });
  const modal = page.locator("#aistProjectModal");
  await expect(
    modal.getByRole("button", { name: "Close", exact: true }),
  ).toBeInViewport();
  expect(
    await modal.evaluate((node) => node.scrollWidth <= node.clientWidth),
  ).toBe(true);
  await modal.screenshot({ path: "test-results/dast-admin-mobile.png" });
  await page.setViewportSize({ width: 1280, height: 720 });

  await task(page)
    .getByLabel(
      "Stop this investigation. Previously published targets remain available.",
    )
    .check();
  await task(page)
    .getByRole("button", { name: "Cancel investigation", exact: true })
    .click();
  await expect(task(page).locator('[data-dast="state"]')).toHaveText("Cancelled", {
    timeout: 30_000,
  });
});

for (const sourceArchive of [false, true]) {
  test(`reviews a real model ${sourceArchive ? "source archive" : "blackbox"} proposal and publishes its project binding`, async ({
    page,
  }) => {
    test.skip(
      !projectName || !process.env.PLAYWRIGHT_DAST_LIVE_MODEL,
      "Requires an isolated DAST worker connected to a real model backend",
    );
    test.setTimeout(20 * 60_000);
    await openTargetForm(page);
    const target = `browser-${sourceArchive ? "source" : "catalog"}-${Date.now()}`;
    const title = `Public catalog ${target}`;
    if (sourceArchive) {
      await task(page).getByLabel("Target type").click();
      await page.getByTitle("source-driven").click();
    }
    await task(page)
      .getByLabel("Additional context (optional)")
      .fill(
        (sourceArchive
          ? `Onboard ${target}. I will attach a source archive in this conversation; read its application title and routes. `
          : `Onboard ${target}, a public read-only product catalog API titled "${title}". ` +
            "GET /products returns a JSON array of public product names. ") +
          "No authentication, AWS or Git repository is involved. The deployment address is missing; " +
          "ask me for it before proposing a target. " +
          "After my reply, derive checks from the corpus and propose the target with an AIST binding. " +
          "The deployment is not running yet: mark runtime verification as pending and do not invent evidence.",
      );
    await task(page)
      .getByLabel(
        "Register accounts using temporary email and save credentials",
      )
      .uncheck();
    await task(page)
      .getByRole("button", { name: "Start investigation", exact: true })
      .click();
    const conversation = task(page).locator("deep-chat #messages");
    await expect(conversation.locator(".ai-message")).not.toHaveCount(0, {
      timeout: 10 * 60_000,
    });
    if (sourceArchive) {
      const directory = mkdtempSync(join(tmpdir(), "dast-source-"));
      try {
        writeFileSync(
          join(directory, "app.py"),
          `from fastapi import FastAPI\napp = FastAPI(title=${JSON.stringify(title)})\n` +
            '@app.get("/products")\ndef products():\n    return ["Public product"]\n',
        );
        await attachResource(page, "Source archive", {
          name: "application.tar",
          mimeType: "application/x-tar",
          buffer: execFileSync("tar", ["-cf", "-", "-C", directory, "app.py"]),
        });
      } finally {
        rmSync(directory, { recursive: true, force: true });
      }
    }
    await task(page)
      .locator('deep-chat [contenteditable="true"]')
      .fill(
        "Use https://catalog.example.test in tier test with read-only rules. The deployment is not running yet; " +
          "do not probe it or enable autonomous execution. No more inputs are available. Propose the description " +
          "and public checks, retain the application title, and include an AIST binding with runtime verification pending.",
      );
    await task(page).locator('deep-chat [contenteditable="true"]').press("Enter");
    const approve = task(page).getByRole("button", {
      name: "Approve and publish",
      exact: true,
    });
    await expect(approve).toBeVisible({ timeout: 10 * 60_000 });
    await expect(task(page).getByRole("tab", { name: /^Limitations/ })).toBeVisible();
    await task(page).getByRole("tab", { name: /^Checks/ }).click();
    await expect(task(page).locator(".dast-table .ant-table-row").first()).toBeVisible();
    await expect(approve).toBeDisabled();
    await task(page)
      .getByRole("checkbox", { name: /^I approve publishing/ })
      .check();
    await approve.click();
    await expect(task(page).locator('[data-dast="binding-results"]')).toContainText(
      "Binding created for this project.",
      { timeout: 120_000 },
    );
    await page.locator("#aistProjectModal").screenshot({
      path: `test-results/dast-onboarding-${sourceArchive ? "source" : "blackbox"}-published.png`,
    });
  });
}

test("approves a prepared provider proposal and manages the resulting binding in the project admin", async ({
  page,
}) => {
  const target = process.env.PLAYWRIGHT_DAST_PROPOSED_TARGET;
  test.skip(
    !projectName || !target,
    "Requires an unapproved proposal in the isolated provider instance",
  );
  test.setTimeout(120_000);
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await loginByApi(page);
  await page.goto("/aist-admin/aist/projects/");
  await page
    .locator(`tr[data-project-name="${projectName}"] .aist-project-edit-btn`)
    .click();
  await page.locator('[data-project-tab="dast"]').click();
  await page
    .getByRole("navigation", { name: "Onboarding conversations" })
    .locator(".dast-session-select")
    .filter({ hasText: target! })
    .filter({ hasText: "Your decision is needed" })
    .click();
  const approve = task(page).getByRole("button", {
    name: "Approve and publish",
    exact: true,
  });
  await expect(approve).toBeDisabled();
  await expect(task(page).getByRole("tab", { name: /^Limitations/ })).toBeVisible();
  await task(page)
    .getByRole("checkbox", { name: /^I approve publishing/ })
    .check();
  await expect(approve).toBeEnabled();
  await page
    .locator("#aistProjectModal")
    .screenshot({ path: "test-results/dast-admin-review.png" });
  await approve.click();
  await expect(task(page).locator('[data-dast="binding-results"]')).toContainText(
    "Binding created for this project.",
    { timeout: 60_000 },
  );
  await page
    .getByRole("button", { name: "Project bindings" })
    .click();
  const binding = page.locator(".dast-binding").filter({ hasText: target! });
  await expect(binding).toBeVisible();
  await binding.getByRole("button", { name: "Edit binding" }).click();
  await expect(
    page.getByRole("combobox", { name: "Source repository" }),
  ).toBeHidden();
  await page.locator(".dast-bindings").getByLabel("Binding enabled").uncheck();
  let releaseSave!: () => void;
  const saving = new Promise<void>((resolve) => {
    releaseSave = resolve;
  });
  const bindingRoute = "**/aist-admin/api/v2/aist/projects/*/dast-bindings/";
  await page.route(bindingRoute, async (route) => {
    if (route.request().method() === "POST") await saving;
    await route.continue();
  });
  await page.getByRole("button", { name: "Save binding", exact: true }).click();
  await expect(
    binding.getByRole("button", { name: "Edit binding" }),
  ).toBeDisabled();
  await expect(
    binding.getByRole("button", { name: "Remove binding" }),
  ).toBeDisabled();
  await expect(
    page.getByRole("button", { name: "Save binding", exact: true }),
  ).toBeDisabled();
  releaseSave();
  await expect(page.getByRole("button", { name: "Save binding", exact: true })).toHaveCount(0);
  await binding.getByRole("button", { name: "Edit binding" }).click();
  await expect(page.locator(".dast-bindings").getByLabel("Binding enabled")).not.toBeChecked();
  await page
    .locator("#aistProjectModal")
    .screenshot({ path: "test-results/dast-admin-binding.png" });
  await page.unroute(bindingRoute);
  let releaseDelete!: () => void;
  const deleting = new Promise<void>((resolve) => {
    releaseDelete = resolve;
  });
  const deleteRoute = "**/aist-admin/api/v2/aist/dast-bindings/*/";
  await page.route(deleteRoute, async (route) => {
    await deleting;
    await route.continue();
  });
  await binding.getByRole("button", { name: "Remove binding" }).click();
  await page.locator(".ant-modal").getByRole("button", { name: "Remove binding" }).click();
  await expect(
    binding.getByRole("button", { name: "Edit binding" }),
  ).toBeDisabled();
  await expect(
    page.getByRole("button", { name: "Save binding", exact: true }),
  ).toBeDisabled();
  releaseDelete();
  await expect(binding).toHaveCount(0);
  await page.unroute(deleteRoute);
  const emptyProject = process.env.PLAYWRIGHT_DAST_EMPTY_PROJECT;
  if (emptyProject) {
    await page.getByRole("button", { name: "Close", exact: true }).click();
    await page
      .locator(`tr[data-project-name="${emptyProject}"] .aist-project-edit-btn`)
      .click();
    await page.locator('[data-project-tab="dast"]').click();
    await expect(page.getByText("Open a conversation or add a new target.")).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Onboarding conversations" }).getByRole("button")).toHaveCount(0);
  }
  expect(errors).toEqual([]);
});
