import { expect, test } from "@playwright/test";
import { loginByApi } from "./support";
import providerStatuses from "./fixtures/dast-queue-statuses.json" with { type: "json" };
import { queuePresentationFixture } from "./fixtures/dast-queue-presentation";

const pipeline = "demo-ledger-worker-dast-run-03";
const endpoint = `**/api/v2/aist/pipelines/${pipeline}/dast-queue/**`;
const path = `/aist-admin/aist/pipelines/${pipeline}/`;

test.beforeEach(async ({ page }) => {
  await loginByApi(page);
});

test("the real admin preserves provider phase totals, active work, technical work and parent navigation", async ({
  page,
}) => {
  const payload = queuePresentationFixture();
  await page.route(endpoint, (route) => route.fulfill({ json: payload }));
  await page.goto(path);
  await expect(page.locator("[data-phase]")).toHaveCount(2);
  await expect(page.locator("[data-phase]").first()).toHaveAttribute(
    "data-phase",
    "discovery-x",
  );
  await expect(page.locator(".wb-remaining")).toContainText("47");
  await expect(page.locator('[data-job-id="technical"]')).toHaveCount(0);
  await page.getByLabel("Search queue").fill("no match");
  await expect(page.locator(".wb-remaining")).toContainText("47");
  await expect(page.locator('[data-active-job="first"]')).toBeVisible();
  await page.locator(".wb-remaining").click();
  await expect(page.locator('[data-job-id="technical"]')).toBeVisible();
  await page
    .locator('[data-active-job="first"]')
    .getByRole("button", { name: "Job first", exact: true })
    .click();
  await page.getByRole("button", { name: "parent", exact: true }).click();
  await expect(page.locator(".item-heading")).toHaveText("Job parent");
  await page.getByRole("button", { name: "Back to child job" }).click();
  await expect(page.locator(".item-heading")).toHaveText("Job first");
});

test("live attempts and phase tokens update without losing selection", async ({
  page,
}) => {
  const payload = queuePresentationFixture();
  payload.page.items[0].attempt = 0;
  await page.route(endpoint, (route) => route.fulfill({ json: payload }));
  await page.goto(path);
  // Attempt, Tokens and Actions are the row's last three columns.
  const attempt = page.locator('[data-job-id="first"]').getByRole("cell").nth(-3);
  await expect(page.getByRole("columnheader", { name: "Attempt", exact: true })).toBeVisible();
  await expect(attempt).toHaveText("0");
  await expect(page.locator(".wb-token-chart").first()).toHaveAttribute(
    "aria-label",
    /1.234/,
  );
  payload.page.presentation.phases[1].metrics![0].values[0].value = 9876;
  payload.page.items[0].attempt = 3;
  payload.fetched_at = new Date(Date.now() + 1000).toISOString();
  await expect(page.locator(".wb-token-chart").first()).toHaveAttribute(
    "aria-label",
    /9.876/,
    { timeout: 15_000 },
  );
  await expect(page.locator("#dq-revision")).toHaveText("revision 7");
  await expect(attempt).toHaveText("3");
  await expect(page.locator('[data-phase="checks-y"]')).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await page.getByRole("button", { name: "All phases", exact: true }).click();
  await expect(page.getByRole("columnheader", { name: "Phase", exact: true })).toBeVisible();
  await expect(attempt).toHaveText("3");
});

test("an offered control submits its required field, item identity and captured revision", async ({
  page,
}) => {
  const payload = queuePresentationFixture();
  payload.page.items[0].actions[0].fields.push({
    name: "asset",
    type: "enum",
    label: "Asset",
    required: false,
    read_only: false,
    renderable: true,
    value: ["existing-a", "existing-b"] as never,
    values: [
      { id: "existing-a", title: "Existing A" },
      { id: "existing-b", title: "Existing B" },
    ],
  } as never);
  const decisions: Record<string, unknown>[] = [];
  await page.route(endpoint, async (route) => {
    if (route.request().method() === "POST") {
      decisions.push(route.request().postDataJSON());
      await route.fulfill({
        status: 202,
        json: { request_id: decisions[0].request_id },
      });
    } else if (route.request().url().includes("/command/")) {
      await route.fulfill({
        json: {
          state: "done",
          done: true,
          answered_at: new Date().toISOString(),
          accepted: true,
          receipt: { status: "applied", before_revision: 7, revision: 8 },
        },
      });
    } else await route.fulfill({ json: payload });
  });
  await page.goto(path);
  await page
    .locator('[data-job-id="first"]')
    .getByRole("button", { name: "Provider command", exact: true })
    .click();
  const dialog = page.getByRole("dialog");
  await dialog
    .getByRole("button", { name: "Apply provider command", exact: true })
    .click();
  expect(decisions).toEqual([]);
  await dialog.getByLabel("Reason", { exact: true }).fill("Operator decision");
  await dialog
    .getByRole("button", { name: "Apply provider command", exact: true })
    .click();
  await expect(dialog).not.toBeVisible();
  expect(decisions).toHaveLength(1);
  expect(decisions[0]).toMatchObject({
    action: "provider-command",
    item_id: "first",
    expected_revision: 7,
    values: { reason: "Operator decision" },
  });
  expect(decisions[0].values).toEqual({ reason: "Operator decision" });
  await expect(page.locator("#dq-command-status")).toContainText("Receipt:");
});

for (const width of [1440, 390]) {
  test(`finished queue notices remain distinct without repeating the run status at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1000 });
    const payload = queuePresentationFixture();
    delete (payload.page as { presentation?: unknown }).presentation;
    payload.page.mutations_frozen = true;
    payload.page.run_state = "failed_with_partial_results";
    const runState = {
      id: payload.page.run_state,
      label: "Failed with partial results",
      help: "Failed after delivering part of what it owed.",
      icon: "alert", severity: "bad", group: "settled",
    };
    payload.descriptor.vocabulary.run_state = [runState];
    await page.route(endpoint, (route) => route.fulfill({ json: payload }));
    await page.goto(path);
    const queue = page.locator("#dast-queue");
    await expect(queue.getByText(/Failed with partial results/)).toHaveCount(1);
    await expect(queue.getByText(runState.help, { exact: true })).toHaveCount(0);
    await expect(queue.locator("#dq-state")).toHaveAttribute("title", runState.help);
    const metricsNotice = queue.locator(".wb > .ant-alert").filter({ hasText: "DAST has not provided phase progress or token usage" });
    await expect(metricsNotice).toBeVisible();
    await expect(page.locator('[data-job-id="first"]')).toBeVisible();
    const header = await queue.locator(".wb-header").boundingBox();
    const notice = await metricsNotice.boundingBox();
    expect(notice!.y - header!.y - header!.height).toBeGreaterThanOrEqual(12);
    await queue.screenshot({ path: test.info().outputPath(`queue-notices-after-${width}.png`) });

    payload.page.dropped_rows = 2;
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    const warning = page.locator("#dq-bands");
    await expect(warning).toContainText("2 row(s) could not be read.");
    const warningBox = await warning.boundingBox();
    const nextNotice = await metricsNotice.boundingBox();
    expect(nextNotice!.y - warningBox!.y - warningBox!.height).toBeGreaterThanOrEqual(12);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
  });

  test(`accepted queue layout keeps compact controls and visible telemetry at ${width}px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 1000 });
    await page.route(endpoint, (route) =>
      route.fulfill({ json: queuePresentationFixture() }),
    );
    await page.goto(path);
    await expect(page.locator(".wb-token-chart")).toHaveCount(2);
    await expect(page.locator('[data-job-id="first"]')).toBeVisible();
    const sizes = await page
      .locator('[data-job-id="first"] .wb-icon-action')
      .evaluateAll((buttons) =>
        buttons.map((button) => {
          const rect = button.getBoundingClientRect();
          return { width: rect.width, height: rect.height };
        }),
      );
    expect(sizes).toHaveLength(2);
    for (const size of sizes) {
      expect(size.width).toBe(28);
      expect(size.height).toBe(28);
    }
    const overflow = await page.evaluate(
      () =>
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth,
    );
    await page.locator("#dast-queue").screenshot({
      path: test.info().outputPath(`production-queue-${width}.png`),
    });
    expect(overflow).toBeLessThanOrEqual(1);
  });
}

test("mobile navigation releases the content width and remains usable", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route(endpoint, (route) =>
    route.fulfill({ json: queuePresentationFixture() }),
  );
  await page.goto(path);
  const menu = page.getByRole("button", {
    name: "Main navigation",
    exact: true,
  });
  await expect(page.locator("#dd-sidebar")).toBeHidden();
  await menu.click();
  await expect(page.locator("#dd-sidebar")).toBeVisible();
  await expect(menu).toHaveAttribute("aria-expanded", "true");
  await page.keyboard.press("Escape");
  await expect(page.locator("#dd-sidebar")).toBeHidden();
  await expect(menu).toBeFocused();
});

test("a reader keeps full item information without queue mutation controls", async ({
  page,
}) => {
  await page.route(endpoint, (route) =>
    route.fulfill({ json: queuePresentationFixture() }),
  );
  await page.route(`**${path}`, async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      body: (await response.text()).replace(
        'data-can-operate="true"',
        'data-can-operate="false"',
      ),
    });
  });
  await page.goto(path);
  await expect(
    page.getByRole("button", { name: "Provider command", exact: true }),
  ).toHaveCount(0);
  await page
    .locator('[data-job-id="first"]')
    .getByRole("button", { name: "Details for first", exact: true })
    .click();
  await expect(page.locator(".item-heading")).toHaveText("Job first");
  await expect(
    page.getByRole("button", { name: "Provider command", exact: true }),
  ).toHaveCount(0);
});

test("a delivery error retains input and retries the same operator decision", async ({
  page,
}) => {
  const decisions: Record<string, unknown>[] = [];
  await page.route(endpoint, async (route) => {
    if (route.request().method() === "POST") {
      decisions.push(route.request().postDataJSON());
      if (decisions.length === 1) await route.abort("connectionfailed");
      else
        await route.fulfill({
          status: 202,
          json: { request_id: decisions[0].request_id },
        });
    } else if (route.request().url().includes("/command/")) {
      await route.fulfill({
        json: {
          state: "done",
          done: true,
          answered_at: new Date().toISOString(),
          accepted: false,
          refusal: {
            code: "PROVIDER_REASON",
            message: "Provider refused the decision",
          },
        },
      });
    } else await route.fulfill({ json: queuePresentationFixture() });
  });
  await page.goto(path);
  await page
    .locator('[data-job-id="first"]')
    .getByRole("button", { name: "Provider command", exact: true })
    .click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Reason", { exact: true }).fill("Keep my reason");
  await dialog
    .getByRole("button", { name: "Apply provider command", exact: true })
    .click();
  await expect(dialog.getByRole("alert").last()).toContainText(
    "Delivery is unconfirmed",
  );
  await expect(dialog.getByLabel("Reason", { exact: true })).toHaveValue(
    "Keep my reason",
  );
  await dialog
    .getByRole("button", { name: "Apply provider command", exact: true })
    .click();
  await expect(page.locator("#dq-command-status")).toContainText(
    "Provider refused the decision",
  );
  expect(decisions).toHaveLength(2);
  expect(decisions[0]).toEqual(decisions[1]);
  await page.getByRole("button", { name: "Refresh", exact: true }).click();
  await expect(page.locator("#dq-command-status")).toContainText(
    "Provider refused the decision",
  );
});

test("an older provider keeps its cards and controls without invented phase totals", async ({
  page,
}) => {
  const payload = queuePresentationFixture();
  const { presentation: _presentation, ...legacyPage } = payload.page;
  await page.route(endpoint, (route) =>
    route.fulfill({ json: { ...payload, page: legacyPage } }),
  );
  await page.goto(path);
  await expect(
    page.getByText(
      "DAST has not provided phase progress or token usage for this snapshot.",
      {
        exact: true,
      },
    ),
  ).toBeVisible();
  await expect(page.locator('[data-active-job="first"]')).toBeVisible();
  await page.getByRole("button", { name: "Checks", exact: true }).click();
  await expect(page.locator(".wb-remaining")).toContainText("—");
  await expect(page.locator(".wb-token-chart")).toHaveCount(0);
  await expect(page.locator('[data-job-id="technical"]')).toBeVisible();
});

test("a manual refresh updates the open card and removes controls for a missing item", async ({
  page,
}) => {
  const payload = queuePresentationFixture();
  await page.route(endpoint, (route) => route.fulfill({ json: payload }));
  await page.goto(path);
  await page
    .locator('[data-job-id="first"]')
    .getByRole("button", { name: "Details for first", exact: true })
    .click();
  Object.assign(payload.page.items[0], {
    queue_item: "Updated provider title",
    title: "Updated provider title",
  });
  // The visible toolbar is behind the drawer; invoke the same refresh button without dismissing the card.
  await page
    .locator("#dq-refresh")
    .evaluate((button) => (button as HTMLButtonElement).click());
  await expect(page.locator(".item-heading")).toHaveText(
    "Updated provider title",
  );
  payload.page.items = payload.page.items.filter(
    (item) => item.item_id !== "first",
  );
  await page
    .locator("#dq-refresh")
    .evaluate((button) => (button as HTMLButtonElement).click());
  await expect(page.locator(".ant-drawer-body")).toContainText(
    "This item is missing from the latest snapshot",
  );
  await expect(
    page
      .locator(".ant-drawer-footer")
      .getByRole("button", { name: "Provider command", exact: true }),
  ).toHaveCount(0);
});

test("unreported metric series stay unknown while observed zero remains zero", async ({
  page,
}) => {
  const payload = queuePresentationFixture();
  const metric = payload.page.presentation.phases[1].metrics![0];
  const values: Array<{ id: string; label: string; value: number | null }> = [
    { ...metric.values[0], value: 0 },
    { ...metric.values[1], value: null },
  ];
  await page.route(endpoint, (route) =>
    route.fulfill({
      json: {
        ...payload,
        page: {
          ...payload.page,
          presentation: {
            ...payload.page.presentation,
            phases: [
              payload.page.presentation.phases[0],
              {
                ...payload.page.presentation.phases[1],
                metrics: [{ ...metric, values }],
              },
            ],
          },
        },
      },
    }),
  );
  await page.goto(path);
  await expect(page.locator(".wb-token-chart")).toHaveAttribute(
    "aria-label",
    "Input / output: Input 0, Output not provided",
  );
  await expect(
    page.getByText("Not provided: Output", { exact: true }),
  ).toBeVisible();
});

// Vocabulary captured from isolated DAST-generated state examples; the page data below is simulated.
for (const status of providerStatuses) {
  test(`provider status ${status.id} retains its label, icon and card`, async ({
    page,
  }) => {
    const payload = queuePresentationFixture();
    payload.descriptor.vocabulary.status.push(status);
    payload.page.items[0].status = status.id;
    await page.route(endpoint, (route) => route.fulfill({ json: payload }));
    await page.goto(path);
    const row = page.locator('[data-job-id="first"]');
    await expect(row.getByText(status.label, { exact: true })).toBeVisible();
    await expect(row.locator(".ant-tag .anticon svg").first()).toBeVisible();
    await row
      .locator("td")
      .nth(1)
      .screenshot({
        path: test.info().outputPath(`production-state-${status.id}.png`),
      });
    await row
      .getByRole("button", { name: "Details for first", exact: true })
      .click();
    await expect(
      page.locator(".ant-drawer-body").getByText(status.label, { exact: true }),
    ).toBeVisible();
  });
}

test("a large queue keeps ordered phases, active work and reachable row controls across pagination", async ({
  page,
}) => {
  const payload = queuePresentationFixture();
  const phase = payload.page.presentation.phases[1];
  payload.page.presentation.phases = Array.from({ length: 11 }, (_, index) => ({
    ...structuredClone(phase),
    id: `phase-${index}`,
    label: `Provider phase ${index}`,
    active: index === 5,
    total_label: index === 5 ? "232 jobs total" : "0 jobs total",
  }));
  payload.page.presentation.default_phase_id = "phase-5";
  payload.page.presentation.active_item_ids = ["last-active"];
  payload.page.presentation.control_item_ids = [];
  const row = payload.page.items[0];
  payload.page.items = Array.from({ length: 232 }, (_, index) => {
    const title = `Investigation ${index}: ${"A long provider supplied work description. ".repeat(5)}`;
    return {
      ...structuredClone(row),
      item_id: index === 231 ? "last-active" : `job-${index}`,
      phase: "phase-5",
      parent_job_id: "",
      queue_item: title,
      title,
    };
  });
  payload.page.total = 232;
  Object.assign(payload.page, { next_offset: null });
  await page.route(endpoint, (route) => route.fulfill({ json: payload }));
  await page.goto(path);
  await expect(page.locator("[data-phase]")).toHaveCount(11);
  expect(
    await page
      .locator("[data-phase]")
      .evaluateAll((elements) =>
        elements.map((element) => element.getAttribute("data-phase")),
      ),
  ).toEqual(Array.from({ length: 11 }, (_, index) => `phase-${index}`));
  await expect(page.locator('[data-active-job="last-active"]')).toBeVisible();
  await expect(page.locator("[data-job-id]")).toHaveCount(8);
  await page.locator(".ant-pagination-next button").click();
  await expect(page.locator('[data-job-id="job-8"]')).toBeVisible();
  await page
    .locator('[data-job-id="job-8"]')
    .getByRole("button", { name: "Details for job-8", exact: true })
    .click();
  await expect(page.locator(".item-heading")).toContainText("Investigation 8:");
  await page
    .locator(".ant-drawer-footer")
    .getByRole("button", { name: "Close", exact: true })
    .click();
  await page.getByLabel("Search queue").fill("not-a-matching-description");
  await expect(page.locator("[data-job-id]")).toHaveCount(0);
  await expect(page.locator('[data-active-job="last-active"]')).toBeVisible();
  await expect(page.locator(".wb-remaining")).toContainText("47");
});

test("a disappearing status filter stays empty instead of showing unrelated jobs", async ({
  page,
}) => {
  const payload = queuePresentationFixture();
  await page.route(endpoint, (route) => route.fulfill({ json: payload }));
  await page.goto(path);
  await page.locator(".wb-remaining").click();
  await expect(page.locator('[data-job-id="technical"]')).toBeVisible();
  payload.page.presentation.phases[1].remaining = undefined as never;
  payload.page.presentation.phases[1].counts = [];
  await expect(page.locator("[data-job-id]")).toHaveCount(0, {
    timeout: 10000,
  });
  await expect(page.locator('[data-active-job="first"]')).toBeVisible();
});

test("the selected phase is visible in the narrow sequence without changing phase order", async ({
  page,
}) => {
  const payload = queuePresentationFixture();
  const current = payload.page.presentation.phases[1];
  payload.page.presentation.phases = Array.from({ length: 11 }, (_, index) => ({
    ...current,
    id: `opaque-${index}`,
    label: `Phase ${index}`,
    active: index === 8,
  }));
  payload.page.presentation.default_phase_id = "opaque-8";
  await page.setViewportSize({ width: 390, height: 1000 });
  await page.route(endpoint, (route) => route.fulfill({ json: payload }));
  await page.goto(path);
  const selected = page.locator('[data-phase="opaque-8"]');
  // Bring the queue into view vertically without scrolling its selected phase horizontally.
  await page.locator(".wb-sequence").scrollIntoViewIfNeeded();
  await expect(selected).toBeInViewport();
  expect((await selected.boundingBox())!.width).toBeGreaterThanOrEqual(66);
  const counts = selected.locator(".wb-phase-counts > span");
  expect(await counts.count()).toBeGreaterThan(0);
  for (const count of await counts.all()) {
    // A phase's multi-digit count must stay on one line beside its icon.
    expect(
      await count.evaluate((element) => {
        const text = [...element.childNodes].find(
          (node) =>
            node.nodeType === Node.TEXT_NODE && node.textContent?.trim(),
        );
        if (!text) return 0;
        const range = document.createRange();
        range.selectNodeContents(text);
        return range.getClientRects().length;
      }),
    ).toBe(1);
  }
  await expect(page.locator("[data-phase]").first()).toHaveAttribute(
    "data-phase",
    "opaque-0",
  );
});

test("discovery updates the ordered phases, remaining work and current jobs during a run", async ({
  page,
}) => {
  const payload = queuePresentationFixture();
  await page.route(endpoint, (route) => route.fulfill({ json: payload }));
  await page.goto(path);
  await expect(page.locator(".wb-remaining")).toContainText("47");
  const discovered = structuredClone(payload.page.presentation.phases[1]);
  discovered.id = "new-provider-phase";
  discovered.label = "Newly discovered work";
  discovered.remaining!.value = 52;
  payload.page.presentation.phases.splice(1, 0, discovered);
  payload.page.presentation.default_phase_id = discovered.id;
  const child = structuredClone(payload.page.items[0]);
  child.item_id = "new-child";
  child.parent_job_id = "first";
  child.phase = discovered.id;
  child.queue_item = "Investigate a newly discovered lead";
  child.title = child.queue_item;
  payload.page.items.push(child);
  payload.page.presentation.active_item_ids.push(child.item_id);
  await expect(
    page.locator('[data-phase="new-provider-phase"]'),
  ).toHaveAttribute("aria-pressed", "true", { timeout: 10000 });
  await expect(page.locator(".wb-remaining")).toContainText("52");
  await expect(page.locator('[data-job-id="new-child"]')).toBeVisible();
  await expect(page.locator('[data-active-job="first"]')).toBeVisible();
  await expect(page.locator('[data-active-job="new-child"]')).toBeVisible();
  expect(
    await page
      .locator("[data-phase]")
      .evaluateAll((elements) =>
        elements.map((element) => element.getAttribute("data-phase")),
      ),
  ).toEqual(["discovery-x", "new-provider-phase", "checks-y"]);
});

test("all-phase provider filters keep working while current jobs remain visible", async ({
  page,
}) => {
  const payload = queuePresentationFixture();
  Object.assign(payload.page.presentation, {
    counts: [
      {
        id: "waiting-anywhere",
        label: "Waiting anywhere",
        value: 2,
        selection: { status: "provider-waiting" },
      },
    ],
    groups: [
      {
        id: "research-anywhere",
        label: "Research anywhere",
        value: 2,
        selection: { contract: "research-facet" },
      },
    ],
  });
  for (const row of payload.page.items)
    Object.assign(row.presentation.facets, {
      contract: [row.item_id === "first" ? "other" : "research-facet"],
    });
  await page.route(endpoint, (route) => route.fulfill({ json: payload }));
  await page.goto(path);
  await page.getByRole("button", { name: "All phases", exact: true }).click();
  await page
    .getByRole("combobox", { name: "Status filter", exact: true })
    .click();
  await page.getByTitle("Waiting anywhere", { exact: true }).click();
  await page.getByRole("combobox", { name: "Work type", exact: true }).click();
  await page.getByTitle("Research anywhere · 2", { exact: true }).click();
  await expect(page.locator('[data-job-id="first"]')).toHaveCount(0);
  await expect(page.locator('[data-job-id="technical"]')).toBeVisible();
  await expect(page.locator('[data-active-job="first"]')).toBeVisible();
});

test("legacy provider vocabulary still filters all-phase status without invented counts", async ({
  page,
}) => {
  const payload = queuePresentationFixture();
  delete (payload.page as { presentation?: unknown }).presentation;
  await page.route(endpoint, (route) => route.fulfill({ json: payload }));
  await page.goto(path);
  await page
    .getByRole("combobox", { name: "Status filter", exact: true })
    .click();
  await page.getByTitle("Waiting", { exact: true }).click();
  await expect(page.locator('[data-job-id="first"]')).toHaveCount(0);
  await expect(page.locator('[data-job-id="technical"]')).toBeVisible();
  await expect(page.locator('[data-active-job="first"]')).toBeVisible();
});
