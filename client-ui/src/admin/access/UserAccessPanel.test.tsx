// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import UserAccessPanel from "./UserAccessPanel";
import type { OrgMember } from "../../lib/orgMembers";

const fetchJson = vi.hoisted(() => vi.fn());
vi.mock("../../lib/api", async (original) => ({
  ...await original<typeof import("../../lib/api")>(), fetchJson,
}));
vi.mock("../../lib/routes", () => ({
  getRoute: (name: string, values?: Record<string, number>) => `${name}/${Object.values(values ?? {}).join("/")}`,
}));

const target = { id: 8, email: "approved@gmail.com", username: "approved", isActive: true, isSuperuser: false, organizationId: 1 };
let member: OrgMember;
let clients: QueryClient[] = [];

beforeEach(() => {
  window.matchMedia = vi.fn().mockImplementation(() => ({ matches: false, addListener: vi.fn(), removeListener: vi.fn() }));
  member = {
    user_id: 8, email: target.email, username: target.username, first_name: "", last_name: "",
    is_active: true, membership_type: "full", role_id: 2, role_name: "Writer",
    has_token: false, token_count: 0, project_grants: [], denied_project_ids: [],
  };
  fetchJson.mockReset().mockImplementation(async (url: string, init?: RequestInit) => {
    if (init?.method) return {};
    if (url.startsWith("manageable_orgs_url")) return { results: [{ id: 1, name: "Acme" }, { id: 2, name: "Other org" }] };
    if (url.startsWith("projects_list_url")) return { results: [
      { id: 10, product_id: 100, product_name: "Payments", organization_id: 1 },
      { id: 20, product_id: 200, product_name: "Other project", organization_id: 2 },
    ] };
    return url === "org_members_url/1" ? [member] : [];
  });
});

afterEach(() => {
  cleanup();
  clients.forEach((client) => client.clear());
  clients = [];
});

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  clients.push(client);
  render(<QueryClientProvider client={client}><UserAccessPanel target={target} /></QueryClientProvider>);
}

async function choose(label: string, option: string) {
  fireEvent.mouseDown(await screen.findByRole("combobox", { name: label }));
  fireEvent.click(await screen.findByRole("option", { name: option }));
}

it("changes an approved user's organization role through the existing membership API", async () => {
  mount();
  await choose("Organization role", "Reader");
  await waitFor(() => expect(fetchJson).toHaveBeenCalledWith("org_member_detail_url/1/8", {
    method: "PATCH", body: JSON.stringify({ role_id: 5 }),
  }));
  expect(await screen.findByRole("status")).toHaveTextContent("Organization role updated.");
  expect(screen.queryByText("Other project")).not.toBeInTheDocument();
});

it("revokes one project and prevents a full member exceeding their organization role", async () => {
  mount();
  fireEvent.mouseDown(await screen.findByRole("combobox", { name: "Access for Payments" }));
  fireEvent.click(screen.getByRole("option", { name: "Maintainer" }));
  expect(fetchJson.mock.calls.some(([, init]) => init?.method)).toBe(false);
  fireEvent.click(screen.getByRole("option", { name: "No access" }));
  await waitFor(() => expect(fetchJson).toHaveBeenCalledWith("org_member_project_grant_detail_url/1/8/10", { method: "DELETE" }));
});

it("allows a restricted member an explicit Maintainer project grant", async () => {
  member.membership_type = "restricted";
  member.role_id = null;
  mount();
  await choose("Access for Payments", "Maintainer");
  await waitFor(() => expect(fetchJson).toHaveBeenCalledWith("org_member_project_grants_url/1/8", {
    method: "POST", body: JSON.stringify({ project_id: 10, role_id: 3 }),
  }));
});

it("shows a rejected role change without claiming it succeeded", async () => {
  mount();
  await screen.findByRole("combobox", { name: "Organization role" });
  fetchJson.mockRejectedValueOnce(new Error("Cannot demote the last owner."));
  await choose("Organization role", "Reader");
  expect(await screen.findByRole("alert")).toHaveTextContent("Cannot demote the last owner.");
  expect(screen.queryByText("Organization role updated.")).not.toBeInTheDocument();
});

it("clears the old organization's projects when selecting another organization", async () => {
  mount();
  await screen.findByText("Payments");
  await choose("Organization", "Other org");
  await screen.findByText("This user is not a member of this organization.");
  expect(screen.queryByText("Payments")).not.toBeInTheDocument();
  await choose("Access scope", "Selected projects only");
  await choose("Access for Other project", "Writer");
  fireEvent.click(screen.getByRole("button", { name: "Add membership" }));
  await waitFor(() => expect(fetchJson).toHaveBeenCalledWith("org_members_url/2", {
    method: "POST", body: JSON.stringify({ email: target.email, project_grants: [{ project_id: 20, role_id: 2 }] }),
  }));
});
