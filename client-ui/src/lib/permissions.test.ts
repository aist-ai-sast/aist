// @vitest-environment jsdom
import { describe, expect, it, vi, beforeEach } from "vitest";
import type { OrganizationMembership, UserProfile } from "./auth";

vi.mock("./auth", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./auth")>();
  return { ...actual, useAuthStatus: vi.fn() };
});

import { useAuthStatus } from "./auth";
import { usePermissions } from "./permissions";
import { renderHook } from "@testing-library/react";

const mockAuth = (profile: UserProfile | null) => {
  (useAuthStatus as ReturnType<typeof vi.fn>).mockReturnValue({
    data: profile,
    isLoading: false,
  });
};

const membership = (organization_id: number, allowed_actions: OrganizationMembership["allowed_actions"]): OrganizationMembership => ({
  organization_id, organization_name: String(organization_id), role_id: 5, role_name: "Reader", allowed_actions,
});

describe("usePermissions", () => {
  beforeEach(() => vi.clearAllMocks());

  it("does not offer management when signed out", () => {
    mockAuth(null);
    expect(renderHook(() => usePermissions()).result.current.actions).not.toContain("org_manage");
  });

  it("uses the selected organization even when the global navigation allows access", () => {
    mockAuth({
      username: "manager", allowed_actions: ["org_manage"],
      organization_memberships: [
        { ...membership(1, ["org_manage"]), role_id: 4, role_name: "Owner" },
        membership(2, []),
      ],
    });
    expect(renderHook(() => usePermissions()).result.current.actions).toContain("org_manage");
    expect(renderHook(() => usePermissions(1)).result.current.actions).not.toContain("create_write_token");
    expect(renderHook(() => usePermissions(2)).result.current.actions).not.toContain("org_manage");
    expect(renderHook(() => usePermissions(3)).result.current.actions).not.toContain("create_write_token");
  });

  it("shows write token creation granted to a restricted member with a Reader baseline", () => {
    mockAuth({ username: "restricted", organization_memberships: [membership(1, ["create_write_token"])] });
    expect(renderHook(() => usePermissions(1)).result.current.actions).toEqual(["create_write_token"]);
  });
});
