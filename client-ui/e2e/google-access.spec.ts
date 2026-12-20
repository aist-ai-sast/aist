import { expect, test } from "@playwright/test";

import { credentialsFor, loginByApi } from "./support";

test("approval selects retain the admin widget after organization and access changes", async ({ page }) => {
  await loginByApi(page);
  await page.goto("/aist-admin/user/access-requests/");
  const applicant = page.getByRole("row").filter({ hasText: "google-applicant@example.test" });
  await applicant.getByRole("link", { name: "Review" }).click();

  // Wait for HTMX's full settle phase: an early Chosen initialization can be undone
  // when HTMX restores the server-rendered class/style attributes on matching IDs.
  await page.evaluate(() => {
    document.addEventListener("htmx:afterSettle", (event) => {
      if (!(event.target instanceof Element) || event.target.id !== "approval-fields") return;
      document.body.dataset.approvalSettles = String(Number(document.body.dataset.approvalSettles ?? 0) + 1);
    });
  });
  let settles = 0;
  const choose = async (id: string, name: string) => {
    await page.locator(`#${id}_chosen .chosen-single`).click();
    await page.locator(`#${id}_chosen .active-result`).filter({ hasText: name }).click();
  };
  for (const [width, access] of [[1440, "Selected projects only"], [390, "Organization member"], [1440, "Selected projects only"]] as const) {
    await page.setViewportSize({ width, height: 1000 });
    await choose("id_access", access);
    await expect(page.locator("body")).toHaveAttribute("data-approval-settles", String(++settles));
    for (const id of ["id_organization", "id_access", "id_role"]) {
      await expect(page.locator(`#${id}`)).toBeHidden();
      await expect(page.locator(`#${id}_chosen`)).toHaveCount(1);
      await expect(page.locator(`#${id}_chosen`)).toBeVisible();
    }
    await page.locator("#id_role_chosen .chosen-single").click();
    const writer = page.locator("#id_role_chosen .active-result").filter({ hasText: "Writer" });
    const option = await writer.elementHandle();
    await page.evaluate(async () => {
      const alert = document.querySelector("#alert_count")!;
      const htmx = (window as unknown as {
        htmx: { ajax: (method: string, url: string, options: { target: Element; swap: string }) => void };
      }).htmx;
      await new Promise<void>((resolve) => {
        alert.addEventListener("htmx:afterSettle", () => resolve(), { once: true });
        htmx.ajax("GET", alert.getAttribute("hx-get")!, { target: alert, swap: "innerHTML" });
      });
    });
    expect(await option!.evaluate((element) => element.isConnected)).toBe(true);
    await writer.click();
    await choose("id_organization", width === 390 ? "Acme Platform" : "Nova Payments");
    await expect(page.locator("body")).toHaveAttribute("data-approval-settles", String(++settles));
    await expect(page.locator("#id_role_chosen .chosen-single")).toContainText("Writer");
    await expect(page.locator(".google-access select:visible")).toHaveCount(0);
    await expect(page.locator("#approval-fields")).toHaveCSS("opacity", "1");
    expect(await page.locator(".google-access").evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: `test-results/access-request-review-${width}.png`, fullPage: true, animations: "disabled" });
  }
});

test("admin entry redirect preserves the browser origin and published port", async ({ request }) => {
  const response = await request.get("/aist-admin", { maxRedirects: 0 });
  expect(response.status()).toBe(301);
  expect(response.headers().location).toBe("/aist-admin/");
});

test("superuser can log in directly through the admin login form", async ({ page }) => {
  const credentials = credentialsFor("admin");
  await page.goto("/aist-admin/login/");
  await page.locator('[name="username"]').fill(credentials.username);
  await page.locator('[name="password"]').fill(credentials.password);
  await page.getByRole("button", { name: "Login", exact: true }).click();
  await expect(page).toHaveURL(/\/aist-admin\/dashboard$/);
  await expect(page.getByRole("navigation", { name: "Main navigation" })).toBeVisible();
});

for (const width of [390, 1440]) {
  test(`Google access pages share the public portal theme at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const pageErrors: string[] = [];
    page.on("pageerror", (error) => pageErrors.push(error.message));

    await page.goto("/auth/access-request/");
    await expect(page.getByRole("heading", { name: "Sign in to AIST" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Sign in with Google", exact: true })).toBeVisible();
    await expect(page.getByRole("link", { name: "Back to sign in" })).toBeVisible();
    const card = page.locator(".aist-card");
    const theme = await card.evaluate((element) => ({
      background: getComputedStyle(element).backgroundColor,
      border: getComputedStyle(element).borderRadius,
    }));
    expect(theme.border).not.toBe("0px");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);

    await page.getByRole("link", { name: "Sign in with Google", exact: true }).click();
    await expect(page.getByRole("heading", { name: /Welcome to AIST|Unable to sign in/ })).toBeVisible();
    await expect(page.locator("h1")).toHaveCSS("text-align", "left");
    const googleButton = page.getByRole("button", { name: "Continue with Google", exact: true });
    if (await googleButton.count()) {
      await expect(page.getByLabel("Google account email")).toBeVisible();
      await expect(page.getByLabel("Google account email")).toHaveAttribute("required", "");
      await expect(page.getByRole("heading", { name: "New to AIST?" })).toBeVisible();
      const logo = googleButton.locator("img");
      await expect(logo).toBeVisible();
      expect(await logo.evaluate((element: HTMLImageElement) => element.complete && element.naturalWidth > 0)).toBe(true);
      await expect(page.locator('input[name="csrfmiddlewaretoken"]')).toHaveCount(1);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);

    const missing = await page.goto("/auth/unknown-google-sso-page/");
    expect(missing?.status()).toBe(404);
    await expect(page.getByRole("heading", { name: "Page Not Found" })).toBeVisible();
    expect(await page.locator(".aist-card").evaluate((element) => ({
      background: getComputedStyle(element).backgroundColor,
      border: getComputedStyle(element).borderRadius,
    }))).toEqual(theme);
    expect(pageErrors).toEqual([]);
  });
}

test("administrator manages roles and projects on the existing user edit form", async ({ page }) => {
  await loginByApi(page);
  const organizationsResponse = await page.request.get("/api/v2/aist/organizations/?manage=true");
  expect(organizationsResponse.ok()).toBe(true);
  const organizations = (await organizationsResponse.json()).results as { id: number; name: string }[];
  const org = organizations.find((item) => item.name === "Acme Platform")!;
  expect(org).toBeTruthy();
  const membersUrl = `/api/v2/aist/organizations/${org.id}/members/`;
  const csrf = (await page.context().cookies()).find((cookie) => cookie.name === "csrftoken")!.value;
  const response = await page.request.post(membersUrl, {
    headers: { "X-CSRFToken": csrf },
    data: { email: `admin-editor-${Date.now()}@example.test`, role_id: 2 },
  });
  expect(response.status(), await response.text()).toBe(201);
  const userId = (await response.json()).user_id as number;
  await page.goto(`/aist-admin/user/${userId}/edit`);
  const panel = page.getByRole("region", { name: "AIST access" });
  await expect(panel).toBeVisible();
  await expect(page.locator('[name="is_superuser"]')).toBeVisible();

  await panel.locator(".aist-admin-select").filter({ has: page.getByRole("combobox", { name: "Organization role" }) })
    .locator(".ant-select-selector").click();
  await page.getByRole("option", { name: "Maintainer", exact: true }).click();
  await expect(panel.getByRole("status")).toContainText("Organization role updated.");
  const project = panel.locator(".project-access-row").first();
  await project.locator(".ant-select-selector").click();
  await page.getByRole("option", { name: "No access", exact: true }).click();
  await expect(panel.getByRole("status")).toContainText("Project access updated.");
  await page.reload();
  await expect(panel.locator(".aist-access-toolbar .ant-select-selection-item").first()).toHaveText("Maintainer");
  await expect(project.locator(".ant-select-selection-item")).toHaveText("No access");

  await page.setViewportSize({ width: 390, height: 900 });
  await panel.scrollIntoViewIfNeeded();
  expect(await panel.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true);
  await expect(project.getByRole("combobox")).toBeVisible();
  await page.screenshot({ path: "test-results/admin-user-access-mobile.png", fullPage: true });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await panel.scrollIntoViewIfNeeded();
  await page.screenshot({ path: "test-results/admin-user-access-desktop.png", fullPage: true });
});

test("organization Google Auth is configured in Integrations and routes a new email to its client", async ({ page, browser }) => {
  await loginByApi(page);
  const organizations = await (await page.request.get("/api/v2/aist/organizations/?manage=true")).json();
  const org = organizations.results[0] as { id: number; name: string };
  const policyUrl = `/aist-admin/user/organization-sign-in/${org.id}/`;
  await page.goto(policyUrl);
  const originalPolicy = await page.locator("#id_google_login_mode").evaluate((element) => {
    const form = (element as HTMLSelectElement).form!;
    return Object.fromEntries(new FormData(form).entries()) as Record<string, string>;
  });
  const csrf = (await page.context().cookies()).find((cookie) => cookie.name === "csrftoken")!.value;
  const domain = `workspace-${Date.now()}.example.test`;
  const clientId = "e2e-organization.apps.googleusercontent.com";
  const integrationName = `E2E Google ${Date.now()}`;
  let integrationId: number | undefined;
  const applicant = await browser.newContext({ baseURL: test.info().project.use.baseURL as string });
  try {
    const policy = await page.request.post(policyUrl, { form: {
      csrfmiddlewaretoken: csrf, google_login_mode: "workspace", google_workspace_domains: domain,
      google_allowed_emails: "", google_accept_requests: "on",
    } });
    expect(policy.ok()).toBe(true);
    await page.goto("/integrations");
    const section = page.locator("section").filter({ hasText: "Org Integrations" }).first();
    await section.getByRole("button", { name: "Add" }).click();
    await section.getByText("Type", { exact: true }).locator("..").getByRole("combobox").click();
    await page.getByRole("option", { name: "Google Auth", exact: true }).click();
    await section.getByPlaceholder("e.g. Production").fill(integrationName);
    await section.getByLabel("Client ID", { exact: true }).fill(clientId);
    await section.getByLabel("Client Secret", { exact: true }).fill("e2e-oauth-fixture-secret");
    await expect(section.getByText("VPN Integration", { exact: true })).toHaveCount(0);
    for (const width of [390, 1440]) {
      await page.setViewportSize({ width, height: 1000 });
      await section.scrollIntoViewIfNeeded();
      expect(await section.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true);
      await page.screenshot({ path: `test-results/google-integration-${width}.png`, fullPage: true });
    }
    const created = page.waitForResponse((response) => response.url().endsWith(`/organizations/${org.id}/integrations/`)
      && response.request().method() === "POST");
    await section.getByRole("button", { name: "Create", exact: true }).click();
    const response = await created;
    expect(response.status(), await response.text()).toBe(201);
    const integration = await response.json();
    integrationId = integration.id;
    expect(integration).not.toHaveProperty("secret");
    expect(integration.config).toEqual({ client_id: clientId });
    await expect(section.getByText(integrationName, { exact: true })).toBeVisible();

    await page.goto(policyUrl);
    await expect(page.getByRole("textbox", { name: "Client ID", exact: true })).toHaveValue(clientId);
    await expect(page.getByLabel("Client Secret", { exact: true })).toHaveValue("");
    const signup = await applicant.newPage();
    let authorizationUrl = "";
    await signup.route("**/auth/google/", async (route) => {
      if (route.request().method() !== "POST") return route.continue();
      const redirect = await route.fetch({ maxRedirects: 0 });
      expect(redirect.status()).toBe(302);
      authorizationUrl = redirect.headers().location;
      // Exercise the real form and server, stopping at the external Google boundary.
      await route.fulfill({ status: 200, contentType: "text/plain", body: "OAuth redirect captured" });
    });
    await signup.goto("/auth/google/");
    await signup.getByLabel("Google account email").fill(`new@${domain}`);
    await signup.getByRole("button", { name: "Continue with Google", exact: true }).click();
    await expect(signup.getByText("OAuth redirect captured")).toBeVisible();
    const authorization = new URL(authorizationUrl);
    expect(authorization.origin).toBe("https://accounts.google.com");
    expect(authorization.searchParams.get("client_id")).toBe(clientId);
    expect(authorization.searchParams.get("login_hint")).toBe(`new@${domain}`);
    expect(authorization.searchParams.get("code_challenge_method")).toBe("S256");
  } finally {
    await applicant.close();
    if (integrationId !== undefined) {
      const removed = await page.request.delete(`/api/v2/aist/integrations/${integrationId}/`, { headers: { "X-CSRFToken": csrf } });
      expect(removed.status()).toBe(204);
    }
    await page.request.post(policyUrl, { form: { ...originalPolicy, csrfmiddlewaretoken: csrf } });
  }
});

test("access request filters use the admin select and keep paging inside its panel", async ({ page }) => {
  await loginByApi(page);
  await page.goto("/aist-admin/user/access-requests/");
  await page.locator("#id_page_size_chosen .chosen-single").click();
  await page.locator("#id_page_size_chosen .active-result").filter({ hasText: /^50$/ }).click();
  await page.getByRole("button", { name: "Filter requests" }).click();
  await expect(page).toHaveURL(/page_size=50/);
  await expect(page.locator("#id_page_size_chosen .chosen-single")).toContainText("50");
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    const paging = page.locator(".access-pagination");
    expect(await paging.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true);
    await expect(paging).toHaveCSS("font-size", "14px");
    await page.screenshot({ path: `test-results/access-request-filters-${width}.png`, fullPage: true });
  }
});
