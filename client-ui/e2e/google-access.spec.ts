import { expect, test } from "@playwright/test";

import { checkColumnAlignment, credentialsFor, loginByApi } from "./support";

test("approval selects retain the admin widget after organization and access changes", async ({ page }) => {
  await loginByApi(page);
  await page.goto("/aist-admin/user/access-requests/");
  const applicant = page.getByRole("row").filter({ hasText: "google-applicant@example.test" });
  await applicant.getByRole("link", { name: "Review" }).click();

  const choose = async (label: string, name: string) => {
    await page.locator(".aist-admin-select").filter({ has: page.getByRole("combobox", { name: label, exact: true }) })
      .locator(".ant-select-selector").click();
    await page.getByRole("option", { name, exact: true }).click();
  };
  await choose("Organization", "Acme Platform");
  for (const [width, access] of [[1440, "Selected projects only"], [390, "Organization member"], [1440, "Selected projects only"]] as const) {
    await page.setViewportSize({ width, height: 1000 });
    await choose("Access scope", access);
    if (access === "Organization member") await choose("Organization role", "Writer");
    else await expect(page.locator(".project-access-row").first()).toBeVisible();
    await expect(page.getByText("Superuser", { exact: true })).toHaveCount(0);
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
      await expect(page.getByRole("heading", { name: "Already invited?" })).toBeVisible();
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

test("administrator manages roles and projects on the existing user edit form", async ({ page, browser, baseURL }) => {
  await loginByApi(page);
  const organizationsResponse = await page.request.get("/api/v2/aist/organizations/?manage=true");
  expect(organizationsResponse.ok()).toBe(true);
  const organizations = (await organizationsResponse.json()).results as { id: number; name: string }[];
  const org = organizations.find((item) => item.name === "Acme Platform")!;
  expect(org).toBeTruthy();
  const membersUrl = `/api/v2/aist/organizations/${org.id}/members/`;
  const csrf = (await page.context().cookies()).find((cookie) => cookie.name === "csrftoken")!.value;
  const email = `admin-editor-${Date.now()}@example.test`;
  const response = await page.request.post(membersUrl, {
    headers: { "X-CSRFToken": csrf }, data: { email, role_id: 2 },
  });
  expect(response.status(), await response.text()).toBe(201);
  expect(await response.json()).toEqual({ email, invitation_id: expect.any(Number) });
  await page.goto("/aist-admin/user/invitations/");
  const table = page.locator(".aist-invitations");
  await expect(table.getByText(email)).toBeVisible();
  await page.setViewportSize({ width: 1440, height: 1000 });
  expect(await table.locator(".ant-table-content").evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true);
  await checkColumnAlignment(table);
  await table.getByRole("columnheader", { name: "Email" }).click();
  await expect(table.getByRole("columnheader", { name: "Email" })).toHaveAttribute("aria-sort", "ascending");
  const mailhog = process.env.PLAYWRIGHT_MAILHOG_URL ?? "http://mailhog:8025";
  async function latestInvitationPath() {
    const inbox = await page.request.get(`${mailhog}/api/v2/search`, { params: { kind: "to", query: email } });
    expect(inbox.ok()).toBe(true);
    const message = (await inbox.json()).items[0];
    expect(message).toBeDefined();
    const html = await page.request.get(`${mailhog}/api/v1/messages/${message.ID}/mime/part/1/download`);
    expect(html.ok()).toBe(true);
    return page.evaluate((body) => {
      const document = new DOMParser().parseFromString(body, "text/html");
      const link = Array.from(document.links).find((element) => element.textContent?.trim() === "Accept invitation");
      const url = new URL(link!.href);
      return url.pathname + url.search + url.hash;
    }, await html.text());
  }
  const path = await latestInvitationPath();
  const owner = await browser.newPage({ baseURL });
  await loginByApi(owner, credentialsFor("org_owner"));
  await owner.goto("/users");
  const add = owner.getByRole("dialog");
  await owner.getByRole("button", { name: "Add user" }).click();
  await expect(add.getByText("Account type")).toHaveCount(0);
  await add.getByPlaceholder("name@company.com").fill(email);
  await add.getByRole("button", { name: "Add user" }).click();
  await expect(owner.getByText(/Invitation created for/)).toBeVisible();
  const secondPath = await latestInvitationPath();
  expect(secondPath).not.toBe(path);
  await page.goto("/users");
  await page.getByRole("button", { name: "Organization", exact: true }).click();
  await page.getByRole("option", { name: "Acme Platform", exact: true }).click();
  await expect(page.getByRole("button", { name: "Manage access" }).first()).toBeVisible();
  await page.getByRole("tab", { name: "Invitations" }).click();
  await expect(page.getByRole("row").filter({ hasText: email })).toContainText("Pending");
  const guest = await browser.newPage({ baseURL });
  await guest.goto(path);
  await expect(guest.getByText(email)).toBeVisible();
  await guest.locator("details:not([open]) summary").count().then(async (closed) => {
    if (closed) await guest.locator("summary").click();
  });
  await guest.locator("[name=new_password1]").fill("Fixture!Pass2026-aist");
  await guest.locator("[name=new_password2]").fill("Fixture!Pass2026-aist");
  await guest.locator("[name=new_password2]").press("Enter");
  await expect(guest.getByText("Your account is ready")).toBeVisible();
  await guest.getByRole("link", { name: "Sign in to AIST" }).click();
  await expect(guest.getByPlaceholder("username")).toHaveValue(email);
  await guest.getByPlaceholder("password").fill("Fixture!Pass2026-aist");
  await guest.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(guest.getByRole("heading", { name: "Security Dashboard" })).toBeVisible();
  await page.getByRole("tab", { name: "Members" }).click();
  await expect(page.getByRole("row").filter({ hasText: email })).toContainText("Writer");
  // Accepting one organization's invitation grants nothing in another: that one waits for its own answer.
  await owner.reload();
  await expect(owner.getByRole("row").filter({ hasText: "org_owner@example.local" })).toBeVisible();
  await expect(owner.getByRole("row").filter({ hasText: email })).toHaveCount(0);
  await owner.getByRole("tab", { name: "Invitations" }).click();
  await expect(owner.getByRole("row").filter({ hasText: email })).toContainText("Pending");
  await guest.goto(secondPath);
  await guest.getByRole("button", { name: "Join", exact: true }).click();
  await expect(guest.getByRole("heading", { name: "You joined Nova Payments" })).toBeVisible();
  await owner.reload();
  await owner.getByRole("tab", { name: "Members" }).click();
  await expect(owner.getByRole("row").filter({ hasText: email })).toContainText("Reader");
  await owner.getByRole("tab", { name: "Invitations" }).click();
  await owner.getByRole("button", { name: "Details for " + email }).click();
  const details = owner.getByRole("dialog");
  await expect(details.getByText("Accepted", { exact: true }).first()).toBeVisible();
  await owner.close();
  const members = await (await page.request.get(membersUrl)).json();
  const userId = members.find((item: { email: string }) => item.email === email).user_id;
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto(`/aist-admin/user/${userId}/edit`);
  const panel = page.getByRole("region", { name: "AIST access" });
  await expect(panel).toBeVisible();
  await expect(page.locator('[name="is_superuser"]')).toBeVisible();

  await panel.locator(".aist-admin-select").filter({ has: page.getByRole("combobox", { name: "Organization role" }) })
    .locator(".ant-select-selector").click();
  await page.getByRole("option", { name: "Maintainer", exact: true }).click();
  await expect(panel.getByRole("status")).toContainText("Organization role updated.");
  const projects = panel.locator(".project-access-row");
  const project = projects.first();
  const limited = await project.locator(".project-access-name").innerText();
  const sibling = await projects.nth(1).locator(".project-access-name").innerText();
  await project.locator(".ant-select-selector").click();
  const projectList = await project.getByRole("combobox").getAttribute("aria-controls");
  await page.locator(`[id="${projectList}"]`).getByRole("option", { name: "Reader", exact: true }).click();
  await expect(project.locator(".ant-select-selection-item")).toHaveText("Reader");
  await guest.goto("/products");
  await expect(guest.getByText(limited, { exact: true }).first()).toBeVisible();
  await expect(guest.getByRole("button", { name: "Add tag to project " + sibling, exact: true })).toBeVisible();
  await expect(guest.getByRole("button", { name: "Add tag to project " + limited, exact: true })).toHaveCount(0);
  await guest.close();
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

  async function removeMembership() {
    await panel.getByRole("button", { name: "Remove membership" }).click();
    await page.locator(".ant-popconfirm").getByRole("button", { name: "Remove membership" }).click();
    await expect(panel.getByRole("status")).toHaveText("Organization membership removed.");
    await expect(panel.getByRole("button", { name: "Add membership" })).toBeVisible();
  }

  await removeMembership();
  await panel.getByRole("button", { name: "Add membership" }).click();
  await expect(panel.getByRole("status")).toHaveText("Organization membership added.");
  await expect(panel.locator(".aist-access-toolbar .ant-select-selection-item").first()).toHaveText("Reader");
  await removeMembership();
  await expect(panel.getByText("Organization membership added.")).toHaveCount(0);
});

test("organization Google Auth is configured in Integrations and routes a new email to its client", async ({ page, browser, baseURL }) => {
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
  const applicant = await browser.newContext({ baseURL });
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
    await expect(page.getByRole("link", { name: "Manage Google Auth in Integrations" })).toBeVisible();
    await expect(page.getByLabel("Client Secret", { exact: true })).toHaveCount(0);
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

test("only the admin directory offers a platform invitation", async ({ page }) => {
  await loginByApi(page);
  await page.goto("/aist-admin/user");
  await checkColumnAlignment(page.locator("#users"));
  await page.getByRole("button", { name: "Add user", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.locator(".ant-select-selector").first().click();
  await page.getByRole("option", { name: "Superuser" }).click();
  await expect(dialog.getByText("Full platform access")).toBeVisible();
  await expect(dialog.getByRole("combobox", { name: "Organization" })).toHaveCount(0);
  const email = `platform-invite-${Date.now()}@example.test`;
  await dialog.getByPlaceholder("name@company.com").fill(email);
  await dialog.getByRole("button", { name: "Add user" }).click();
  await expect(page.getByText(`Invitation created for ${email}`, { exact: false })).toBeVisible();
  await page.getByRole("link", { name: /Invitations/ }).click();
  await expect(page.getByRole("row").filter({ hasText: email })).toContainText("Platform");
});
