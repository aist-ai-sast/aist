import { expect, test, type Page } from "@playwright/test";
import type { FindingApi } from "../src/lib/queries";
import { failNextPost, getFirstFindingId, loginByApi, openFindings } from "./support";

test.beforeEach(async ({ page }) => {
  await loginByApi(page);
});

test("a second click while saving a finding note leaves a single entry", async ({ page }) => {
  const id = await getFirstFindingId(page);
  const endpoint = `/api/v2/aist/findings/${id}/notes/`;
  const entry = "Reviewed finding " + Date.now();
  await page.goto("/findings/" + id);
  await page.getByRole("button", { name: "Notes", exact: true }).click();
  const input = page.getByPlaceholder("Add notes for this finding...");
  await input.fill(entry);
  const submit = page.getByRole("button", { name: "Add Notes" });
  await failNextPost(page, "**" + endpoint);
  await submit.click();
  await expect(page.getByText(/Failed to add note:/)).toBeVisible();
  await expect(input).toHaveValue(entry);
  await expect(submit).toBeEnabled();
  let resume!: () => void;
  const pending = new Promise<void>((resolve) => { resume = resolve; });
  await page.route("**" + endpoint, async (route) => {
    if (route.request().method() === "POST") await pending;
    await route.continue();
  });
  try {
    await submit.dblclick();
    await expect(submit).toBeDisabled();
    await expect(input).toBeDisabled();
  } finally {
    resume();
  }
  await expect(input).toHaveValue("");
  await expect(page.getByText(entry, { exact: true })).toHaveCount(1);
  const saved: { entry: string }[] = await (await page.request.get(endpoint)).json();
  expect(saved.filter((note) => note.entry === entry)).toHaveLength(1);
});

test("clicking file in card applies file filter and clear all resets it", async ({ page }) => {
  await openFindings(page);

  const firstCard = page.locator("article[role='button']").first();
  const fileButton = firstCard.getByRole("button", { name: /^File:/ });
  await fileButton.click();

  await expect(page).toHaveURL(/file=/);
  await page.getByRole("complementary").getByRole("button", { name: "Clear all" }).click();
  await expect(page).not.toHaveURL(/file=/);
});

test("clicking project in card applies project filter", async ({ page }) => {
  await openFindings(page);

  const firstCard = page.locator("article[role='button']").first();
  await firstCard.getByRole("button", { name: /^Project:/ }).click();

  await expect(page).toHaveURL(/project_id=/);
  await expect(page.getByText(/Findings · Total/i).first()).toBeVisible();
});

test("clear all resets prefilled findings filters in URL", async ({ page }) => {
  await openFindings(page, "?project_id=1&active=false", { requireCards: false });
  await expect(page).toHaveURL(/project_id=1/);
  await expect(page).toHaveURL(/active=false/);

  await page.getByRole("complementary").getByRole("button", { name: "Clear all" }).click();
  await expect(page).not.toHaveURL(/project_id=/);
  await expect(page).not.toHaveURL(/active=false/);
});

test("bulk edit mode supports selecting and deselecting visible findings", async ({ page }) => {
  await openFindings(page);

  await page.getByRole("button", { name: "Start Bulk Edit" }).click();
  await expect(page.getByText(/^Selected:\s*0$/)).toBeVisible();

  await page.getByRole("button", { name: /Select Visible \(/ }).click();
  await expect(page.getByText(/^Selected:\s*[1-9]\d*$/)).toBeVisible();

  await page.getByRole("button", { name: /Deselect Visible \(/ }).click();
  await expect(page.getByText(/^Selected:\s*0$/)).toBeVisible();
});

test("bulk close requires reason before apply", async ({ page }) => {
  await openFindings(page);

  await page.getByRole("button", { name: "Start Bulk Edit" }).click();
  await page.getByRole("button", { name: /Select Visible \(/ }).click();

  const applyButton = page.getByRole("button", { name: /Apply to \d+/ });
  await expect(applyButton).toBeDisabled();

  await page.getByPlaceholder("Enter reason for audit log").fill("E2E bulk close reason");
  await expect(applyButton).toBeEnabled();
});

async function startBulkSelection(page: Page): Promise<FindingApi[]> {
  const listed = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/v2/aist/findings/");
  await openFindings(page);
  await page.getByRole("button", { name: "Start Bulk Edit" }).click();
  return (await (await listed).json()).results;
}

test("bulk selection respects read-only siblings, later project pages and a released lock", async ({ page }) => {
  let readOnlyProject: number;
  await page.route(/\/api\/v2\/aist\/projects\/(?:\?.*)?$/, async (route) => {
    const url = new URL(route.request().url());
    url.searchParams.set("limit", "1");
    const response = await route.fetch({ url: url.href });
    const payload = await response.json();
    if (!url.searchParams.has("offset")) {
      readOnlyProject = payload.results[0].id;
      payload.results[0].allowed_actions = [];
    }
    await route.fulfill({ response, json: payload });
  });
  const rows = await startBulkSelection(page);
  const writable = rows.filter((row) => row.project_id && row.project_id !== readOnlyProject).map((row) => row.id);
  const reader = rows.find((row) => row.project_id === readOnlyProject)!;
  expect(reader).toBeDefined();
  expect(writable.length).toBeGreaterThan(0);
  await expect(page.getByLabel("Select finding " + reader.id, { exact: true })).toHaveCount(0);
  const selectAll = page.getByRole("button", { name: "Select Visible (" + writable.length + ")" });
  await selectAll.click();
  await page.getByPlaceholder("Enter reason for audit log").fill("Verified fixes");
  const endpoint = "**/api/v2/aist/findings/bulk-status/";
  await page.route(endpoint, (route) => route.fulfill({ status: 423, json: { locked_ids: [writable[0]] } }));
  const submitted = page.waitForRequest(endpoint);
  await page.getByRole("button", { name: "Apply to " + writable.length, exact: true }).click();
  expect((await submitted).postDataJSON().finding_ids).toEqual(writable);
  const locked = page.getByLabel("Select finding " + writable[0], { exact: true });
  await expect(locked).toBeDisabled();
  await page.getByRole("button", { name: "Cancel Bulk Edit" }).click();
  await page.getByRole("button", { name: "Start Bulk Edit" }).click();
  await expect(locked).toBeEnabled();
  await expect(selectAll).toBeEnabled();
});

test("bulk risk approval depends on the selected products only", async ({ page }) => {
  let disabledProject: number;
  await page.route("**/api/v2/aist/projects/", async (route) => {
    const response = await route.fetch();
    const payload = await response.json();
    const [project] = payload.results;
    project.enable_full_risk_acceptance = false;
    disabledProject = project.id;
    await route.fulfill({ response, json: payload });
  });
  const rows = await startBulkSelection(page);
  await page.getByRole("combobox", { name: "BULK ACTION" }).click();
  await page.getByRole("option", { name: "Risk Accept Findings" }).click();
  await page.getByPlaceholder("Enter risk justification").fill("Approved exception");
  const select = async (enabled: boolean) => {
    const row = rows.find((item) => item.project_id && (item.project_id !== disabledProject) === enabled)!;
    await page.getByLabel("Select finding " + row.id, { exact: true }).locator("..").click();
  };
  await select(true);
  await expect(page.getByRole("button", { name: "Apply to 1", exact: true })).toBeEnabled();
  await select(false);
  await expect(page.getByRole("button", { name: "Apply to 2", exact: true })).toBeDisabled();
  await expect(page.getByText(/Full risk acceptance is not enabled/)).toBeVisible();
  await select(false);
  await expect(page.getByRole("button", { name: "Apply to 1", exact: true })).toBeEnabled();
});

test("severity chip updates URL and toggles off", async ({ page }) => {
  await openFindings(page);

  const highChip = page.getByRole("button", { name: "High" }).first();
  await highChip.click();
  await expect(page).toHaveURL(/severity=High/);

  await highChip.click();
  await expect(page).not.toHaveURL(/severity=/);
});

test("finding detail deep-link exposes triage controls", async ({ page }) => {
  const findingId = await getFirstFindingId(page);
  await page.goto(`/findings/${findingId}`);

  await expect(page).toHaveURL(new RegExp(`/findings/${findingId}$`));
  await expect(page.getByText("Finding Detail")).toBeVisible();
  await expect(page.getByRole("button", { name: "Apply Close" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Risk Approval" })).toBeVisible();
});

test("empty findings state offers clear filters recovery", async ({ page }) => {
  await openFindings(page, "?file=__e2e_nonexistent_path__", { requireCards: false });
  await expect(page.getByText("No findings match the current filters")).toBeVisible();
  await page.getByRole("button", { name: "Clear filters" }).click();
  await expect(page).not.toHaveURL(/file=/);
  await expect(page.getByText(/Findings · Total/i).first()).toBeVisible();
});

test("URL filters set on navigation are preserved after page load (no sync loop)", async ({ page }) => {
  // Navigate with multiple severity values (comma-separated CSV format used by buildFindingsFilterSearch)
  // Previously this caused an infinite loop: URL→state→URL churn due to array reference inequality.
  // The fix: JSON.stringify guards on setSelectedSeverities / setSelectedTags / setSelectedRisk.
  await page.goto("/findings?severity=High,Medium");

  // Wait for page to stabilize (findings header rendered)
  await expect(page.getByText(/Findings · Total/i).first()).toBeVisible({ timeout: 15_000 });

  // URL must still contain both severities — no spurious redirect/clear
  await expect(page).toHaveURL(/severity=High%2CMedium|severity=High,Medium/);

  // Both severity filter chips must be active
  await expect(page.getByRole("button", { name: "High" }).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Medium" }).first()).toBeVisible();
});
