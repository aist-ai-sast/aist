// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { membershipOptions, projectOption } from "../lib/testMembershipOptions";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import { fetchJson } from "../lib/api";
import { installMatchMediaStub } from "../lib/testPopoverEnv";
import type { OrgMember } from "../lib/orgMembers";

const pushToast = vi.fn();
const changeRoleMutateAsync = vi.fn();
const inviteMutateAsync = vi.fn();

let mockManageableOrgs: { id: number; name: string }[] = [];
let mockMembers: OrgMember[] = [];
let mockProjects: ReturnType<typeof projectOption>[] = [];
let mockChangeRolePending = false;
let mockInvitePending = false;
let mockRoleIds = [5, 2, 3, 4];
let mockResetPasswordPending = false;

window.__AIST_ROUTES__ = {
  org_members_url: "/organizations/{org_id}/members/",
  org_member_reset_access_url: "/organizations/{org_id}/members/{user_id}/reset-access/",
} as NonNullable<Window["__AIST_ROUTES__"]>;

vi.mock("../lib/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("../lib/api")>(),
  fetchJson: vi.fn(),
}));

vi.mock("../lib/queries", () => ({
  useManageableOrgs: () => ({ data: mockManageableOrgs, isLoading: false }),
}));

vi.mock("../lib/orgMembers", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/orgMembers")>();
  return {
    ...actual,
    useMembershipOptions: () => ({ data: membershipOptions(mockProjects, mockRoleIds), isSuccess: true }),
    useChangeMemberRole: () => ({ mutateAsync: changeRoleMutateAsync, isPending: mockChangeRolePending }),
    useAddUser: () => ({ mutateAsync: inviteMutateAsync, isPending: mockInvitePending }),
    useRemoveMember: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useResetMemberPassword: () => ({ mutateAsync: vi.fn(), isPending: mockResetPasswordPending }),
    useGrantProject: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useRevokeProject: () => ({ mutateAsync: vi.fn(), isPending: false }),
  };
});

vi.mock("../components/ToastProvider", () => ({
  useToast: () => ({ push: pushToast }),
}));

import UsersPage from "./UsersPage";

function renderUsers() {
  const client = new QueryClient({ defaultOptions: { queries: { initialData: mockMembers, refetchOnMount: false, retry: false } } });
  render(<QueryClientProvider client={client}><UsersPage /></QueryClientProvider>);
}

const FULL_MEMBER: OrgMember = {
  user_id: 7,
  username: "jane.doe",
  email: "jane.doe@example.com",
  first_name: "Jane",
  last_name: "Doe",
  is_active: true, allowed_actions: ["change_role", "remove", "reset_password"],
  role_id: 4,
  role_name: "Owner",
  membership_type: "full",
  has_token: false,
  token_count: 0,
};

afterEach(() => {
  cleanup();
});

const RESTRICTED_MEMBER: OrgMember = {
  ...FULL_MEMBER,
  user_id: 8,
  username: "restricted.member",
  email: "restricted.member@example.com",
  first_name: "Restricted",
  last_name: "Member",
  membership_type: "restricted",
  role_name: "Selected projects only",
  role_id: null,
  allowed_actions: ["remove", "reset_access", "reset_password"],
};

beforeEach(() => {
  installMatchMediaStub();
  vi.clearAllMocks();
  mockRoleIds = [5, 2, 3, 4];
  mockManageableOrgs = [];
  mockMembers = [];
  mockProjects = [];
  mockChangeRolePending = false;
  mockInvitePending = false;
  mockResetPasswordPending = false;
  vi.mocked(fetchJson).mockReset();
});

describe("UsersPage — gated on org-membership management, not shown as a bare admin panel", () => {
  it("shows a no-access message and renders none of the member/invite admin UI when the user manages no organizations", () => {
    mockManageableOrgs = [];
    renderUsers();
    expect(screen.getByText("You do not manage any organizations.")).toBeInTheDocument();
    expect(screen.queryByText("Add user")).not.toBeInTheDocument();
    expect(screen.queryByText("Members")).not.toBeInTheDocument();
  });

  it("renders the member list once the user manages at least one organization", () => {
    mockManageableOrgs = [{ id: 1, name: "Acme" }];
    mockMembers = [FULL_MEMBER];
    renderUsers();
    expect(screen.getByText("Jane Doe")).toBeInTheDocument();
    expect(screen.getByText("Results (1)")).toBeInTheDocument();
    expect(screen.getByText("Add user")).toBeInTheDocument();
  });
});

describe("UsersPage — role-change select is guarded against concurrent double-submit", () => {
  beforeEach(() => {
    mockManageableOrgs = [{ id: 1, name: "Acme" }];
    mockMembers = [FULL_MEMBER];
  });

  it("disables the role select while a role change is pending", () => {
    mockChangeRolePending = true;
    renderUsers();
    fireEvent.click(screen.getByText("Manage access"));
    const roleSelect = screen.getByRole("combobox", { name: "Organization role" });
    expect(roleSelect).toBeDisabled();
  });

  it("leaves the role select enabled when no role change is in flight", () => {
    mockChangeRolePending = false;
    renderUsers();
    fireEvent.click(screen.getByText("Manage access"));
    const roleSelect = screen.getByRole("combobox", { name: "Organization role" });
    expect(roleSelect).not.toBeDisabled();
  });
});

describe("UsersPage — invite form is guarded against double-submit", () => {
  beforeEach(() => {
    mockManageableOrgs = [{ id: 1, name: "Acme" }];
    mockMembers = [];
  });

  it("disables Add user and the email field while an invite is pending", () => {
    mockInvitePending = true;
    renderUsers();
    fireEvent.click(screen.getByText("Add user"));
    expect(screen.getByRole("button", { name: "Add user" })).toBeDisabled();
    expect(screen.getByPlaceholderText("name@company.com")).toBeDisabled();
  });

  it("leaves Add user enabled when no invite is in flight", () => {
    mockInvitePending = false;
    renderUsers();
    fireEvent.click(screen.getByText("Add user"));
    expect(screen.getByRole("button", { name: "Add user" })).not.toBeDisabled();
  });
});

describe("UsersPage — Reset password is guarded against rapid repeat clicks", () => {
  beforeEach(() => {
    mockManageableOrgs = [{ id: 1, name: "Acme" }];
    mockMembers = [FULL_MEMBER];
  });

  it("disables Reset password while a reset for this member is pending", () => {
    mockResetPasswordPending = true;
    renderUsers();
    fireEvent.click(screen.getByText("Manage access"));
    expect(screen.getByRole("button", { name: "Reset password" })).toBeDisabled();
  });
});

describe("UsersPage — Access drawer offers an explicit reset for restricted members", () => {
  beforeEach(() => {
    mockManageableOrgs = [{ id: 1, name: "Acme" }];
  });

  it("shows 'Reset to full access' for a restricted member, not the full-member info text", () => {
    mockMembers = [RESTRICTED_MEMBER];
    renderUsers();
    fireEvent.click(screen.getByText("Manage access"));
    expect(screen.getByRole("button", { name: "Reset to full access" })).toBeInTheDocument();
    expect(screen.queryByText(/Each project inherits/)).not.toBeInTheDocument();
  });

  it("does not show 'Reset to full access' for a full member", () => {
    mockMembers = [FULL_MEMBER];
    renderUsers();
    fireEvent.click(screen.getByText("Manage access"));
    expect(screen.queryByRole("button", { name: "Reset to full access" })).not.toBeInTheDocument();
    expect(screen.getByText(/Each project inherits/)).toBeInTheDocument();
  });

  it("resets a restricted member to full access after confirmation", async () => {
    mockMembers = [RESTRICTED_MEMBER];
    vi.mocked(fetchJson).mockResolvedValueOnce(undefined).mockResolvedValueOnce([{ ...RESTRICTED_MEMBER, membership_type: "full", role_id: 5, role_name: "Reader", allowed_actions: ["change_role", "remove"] }]);
    renderUsers();
    fireEvent.click(screen.getByText("Manage access"));
    fireEvent.click(screen.getByRole("button", { name: "Reset to full access" }));
    fireEvent.click(await screen.findByRole("button", { name: "Restore access" }));
    expect(await screen.findByText(/Each project inherits/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Reset to full access" })).not.toBeInTheDocument();
    expect(fetchJson).toHaveBeenNthCalledWith(1, "/organizations/1/members/8/reset-access/", { method: "POST" });
    expect(fetchJson).toHaveBeenNthCalledWith(2, "/organizations/1/members/");
  });

  it("keeps the member restricted when the reset confirmation is dismissed", async () => {
    mockMembers = [RESTRICTED_MEMBER];
    renderUsers();
    fireEvent.click(screen.getByText("Manage access"));
    fireEvent.click(screen.getByRole("button", { name: "Reset to full access" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Restore access" })).not.toBeInTheDocument());
    expect(screen.getByText(/Only the projects granted below/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reset to full access" })).toBeEnabled();
    expect(fetchJson).not.toHaveBeenCalled();
  });
});

describe("UsersPage — Access drawer caps a full member's per-project role at their org role", () => {
  beforeEach(() => {
    mockManageableOrgs = [{ id: 1, name: "Acme" }];
    mockProjects = [projectOption(1, "payments-api")];
  });

  it("greys out roles above the org role for a full member", () => {
    mockProjects = [projectOption(1, "payments-api", { role_id: 2, role_ids: [5, 2] })];
    mockMembers = [{ ...FULL_MEMBER, role_id: 2, role_name: "Writer" }];
    renderUsers();
    fireEvent.click(screen.getByText("Manage access"));

    // The one row's role select, inside the drawer's ProjectAccessEditor.
    fireEvent.click(screen.getAllByRole("combobox").slice(-1)[0]);

    expect(screen.getByRole("option", { name: "Reader" }).getAttribute("aria-disabled")).not.toBe("true");
    expect(screen.getByRole("option", { name: "Writer" }).getAttribute("aria-disabled")).not.toBe("true");
    expect(screen.getByRole("option", { name: "Maintainer" }).getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByRole("option", { name: "Owner" }).getAttribute("aria-disabled")).toBe("true");
  });

  it("does not cap roles for a restricted member", () => {
    mockMembers = [RESTRICTED_MEMBER];
    renderUsers();
    fireEvent.click(screen.getByText("Manage access"));
    fireEvent.click(screen.getAllByRole("combobox").slice(-1)[0]);

    expect(screen.getByRole("option", { name: "Owner" }).getAttribute("aria-disabled")).not.toBe("true");
  });
});

describe("UsersPage — member name/email are rendered as literal text, not markup", () => {
  const XSS_NAME = "<script>alert(1)</script>";
  const XSS_EMAIL = "<img src=x onerror=alert(1)>@example.com";

  it("renders a malicious first_name as escaped text in the member row", () => {
    mockManageableOrgs = [{ id: 1, name: "Acme" }];
    mockMembers = [{ ...FULL_MEMBER, first_name: XSS_NAME, last_name: "" }];
    renderUsers();

    const nameNode = screen.getByText(XSS_NAME);
    expect(nameNode.textContent).toBe(XSS_NAME);
    expect(document.querySelector("script")).toBeNull();
    expect(nameNode).toHaveAttribute("title", XSS_NAME);
  });

  it("renders a malicious email as escaped text in the member row", () => {
    mockManageableOrgs = [{ id: 1, name: "Acme" }];
    mockMembers = [{ ...FULL_MEMBER, email: XSS_EMAIL }];
    renderUsers();

    const emailNode = screen.getByText(XSS_EMAIL);
    expect(emailNode.textContent).toBe(XSS_EMAIL);
    expect(document.querySelector("img[onerror]")).toBeNull();
  });
});

it("disables Owner in the invitation form for a maintainer", () => {
  mockManageableOrgs = [{ id: 1, name: "Acme" }];
  mockRoleIds = [5, 2, 3];
  renderUsers();
  fireEvent.click(screen.getByText("Add user"));
  fireEvent.click(screen.getByRole("combobox", { name: "Organization role" }));
  expect(screen.getByRole("option", { name: "Owner" })).toHaveAttribute("aria-disabled", "true");
  expect(screen.getByRole("option", { name: "Writer" })).not.toHaveAttribute("aria-disabled", "true");
});

it("protects a project Owner grant from individual and bulk edits", () => {
  mockManageableOrgs = [{ id: 1, name: "Acme" }];
  mockRoleIds = [5, 2, 3];
  mockProjects = [projectOption(1, "Payments", { role_id: 4, allowed_actions: [] })];
  mockMembers = [{ ...RESTRICTED_MEMBER, allowed_actions: [] }];
  renderUsers();
  fireEvent.click(screen.getByText("Manage access"));
  expect(screen.getByRole("checkbox", { name: "Select Payments" })).toBeDisabled();
  expect(screen.getByRole("checkbox", { name: "Select all visible projects" })).toBeDisabled();
  expect(screen.getByRole("combobox", { name: "Access for Payments" })).toBeDisabled();
  expect(screen.queryByRole("button", { name: "Remove membership" })).toBeNull();
});
