// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";

import { membershipOptions, projectOption } from "../../lib/testMembershipOptions";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import UserAccessPanel from "./UserAccessPanel";
import { installMatchMediaStub } from "../../lib/testPopoverEnv";
import type { OrgMember } from "../../lib/orgMembers";

const fetchJson = vi.hoisted(() => vi.fn());
vi.mock("../../lib/api", async (original) => ({
  ...await original<typeof import("../../lib/api")>(), fetchJson,
}));
vi.mock("../../lib/routes", () => ({
  getRoute: (name: string, values?: Record<string, number>) => name === "manageable_orgs_url"
    ? "/organizations/?manage=true" : `${name}/${Object.values(values ?? {}).join("/")}`,
}));

const target = { id: 8, email: "approved@gmail.com", username: "approved", isActive: true, isSuperuser: false, organizationId: 1 };
let member: OrgMember;
let payments: ReturnType<typeof projectOption>;
let clients: QueryClient[] = [];

beforeEach(() => {
  installMatchMediaStub();
  payments = projectOption(10, "Payments", { role_id: 2, role_ids: [5, 2] });
  member = {
    user_id: 8, email: target.email, username: target.username, first_name: "", last_name: "",
    is_active: true, allowed_actions: ["change_role", "remove", "reset_access"], membership_type: "full", role_id: 2, role_name: "Writer",
    has_token: false, token_count: 0,
  };
  fetchJson.mockReset().mockImplementation(async (url: string, init?: RequestInit) => {
    if (url === "org_member_project_grants_url/1/8" && init?.method === "POST") {
      payments = projectOption(10, "Payments", { role_id: JSON.parse(String(init.body)).role_id });
    }
    if (init?.method) return {};
    if (url === "/organizations/?manage=true") {
      return { count: 2, next: "/organizations/?manage=true&offset=1", results: [{ id: 1, name: "Acme" }] };
    }
    if (url === "/organizations/?manage=true&offset=1") {
      return { count: 2, next: null, results: [{ id: 2, name: "Other org" }] };
    }
    if (url === "org_member_options_url/1?user_id=8") return membershipOptions([payments]);
    if (url === "org_member_options_url/2") return membershipOptions([projectOption(20, "Other project")]);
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
  payments = projectOption(10, "Payments");
  mount();
  await choose("Access for Payments", "Maintainer");
  await waitFor(() => expect(fetchJson).toHaveBeenCalledWith("org_member_project_grants_url/1/8", {
    method: "POST", body: JSON.stringify({ project_id: 10, role_id: 3 }),
  }));
  await waitFor(() => expect(screen.getByRole("combobox", { name: "Access for Payments" }).parentElement?.parentElement).toHaveTextContent("Maintainer"));
});

it("shows a rejected role change without claiming it succeeded", async () => {
  mount();
  await screen.findByRole("combobox", { name: "Organization role" });
  fetchJson.mockRejectedValueOnce(new Error("Cannot demote the last owner."));
  await choose("Organization role", "Reader");
  expect(await screen.findByRole("alert")).toHaveTextContent("Cannot demote the last owner.");
  expect(screen.queryByText("Organization role updated.")).not.toBeInTheDocument();
});

it("keeps the management filter and clears old projects when selecting an organization from the next page", async () => {
  mount();
  await screen.findByText("Payments");
  await choose("Organization", "Other org");
  await screen.findByText("This user is not a member of this organization.");
  expect(screen.queryByText("Payments")).not.toBeInTheDocument();
  await choose("Access scope", "Selected projects only");
  await choose("Access for Other project", "Writer");
  expect(screen.getByText("Selected projects (1)")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Add membership" }));
  await waitFor(() => expect(fetchJson).toHaveBeenCalledWith("org_member_detail_url/2/8", {
    method: "POST", body: JSON.stringify({ project_grants: [{ project_id: 20, role_id: 2 }] }),
  }));
});
