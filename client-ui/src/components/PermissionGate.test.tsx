// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi, beforeEach } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";

vi.mock("../lib/permissions", () => ({
  usePermissions: vi.fn(),
}));

import { usePermissions } from "../lib/permissions";
import PermissionGate from "./PermissionGate";

afterEach(() => {
  cleanup();
});

const mockPerms = (over: Partial<ReturnType<typeof usePermissions>>) => {
  (usePermissions as ReturnType<typeof vi.fn>).mockReturnValue({
    actions: [],
    isLoading: false,
    ...over,
  });
};

describe("PermissionGate", () => {
  it("keeps edits scoped to one of two projects even for an organization manager", () => {
    mockPerms({ actions: ["org_manage"] });
    render(<>
      <PermissionGate action="finding_edit" projectActions={["finding_edit"]}>Edit Payments</PermissionGate>
      <PermissionGate action="finding_edit" projectActions={[]}>Edit Reporting</PermissionGate>
      <PermissionGate action="finding_edit">Edit unresolved project</PermissionGate>
    </>);
    expect(screen.getByText("Edit Payments")).toBeTruthy();
    expect(screen.queryByText("Edit Reporting")).toBeNull();
    expect(screen.queryByText("Edit unresolved project")).toBeNull();
  });

  beforeEach(() => vi.clearAllMocks());

  it("hides children from a user who cannot manage access (e.g. Reader)", () => {
    mockPerms({ actions: [] });
    render(
      <PermissionGate action="org_manage">
        <button>Manage members</button>
      </PermissionGate>,
    );
    expect(screen.queryByText("Manage members")).toBeNull();
  });

  it("shows children to a manager (Owner/Maintainer/superuser)", () => {
    mockPerms({ actions: ["org_manage"] });
    render(
      <PermissionGate action="org_manage">
        <button>Manage members</button>
      </PermissionGate>,
    );
    expect(screen.getByText("Manage members")).toBeTruthy();
  });

  it("renders loadingFallback while permissions load", () => {
    mockPerms({ isLoading: true });
    render(
      <PermissionGate action="org_manage" loadingFallback={<span>loading</span>}>
        <button>Manage members</button>
      </PermissionGate>,
    );
    expect(screen.getByText("loading")).toBeTruthy();
    expect(screen.queryByText("Manage members")).toBeNull();
  });
});

describe("server-rendered resource decisions", () => {
  it("withholds a command denied for this project without requiring portal auth context", () => {
    const { rerender } = render(<PermissionGate action="project_operate" decision={false}><button>Cancel work</button></PermissionGate>);
    expect(screen.queryByRole("button", { name: "Cancel work" })).toBeNull();
    rerender(<PermissionGate action="project_operate" decision={true}><button>Cancel work</button></PermissionGate>);
    expect(screen.getByRole("button", { name: "Cancel work" })).toBeTruthy();
  });
});
