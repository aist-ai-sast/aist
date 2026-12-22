// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

vi.mock("../lib/permissions", () => ({
  usePermissions: vi.fn(() => ({ actions: ["org_manage"], isLoading: false })),
  useManageableIntegrationTypes: vi.fn(() => []),
}));

import { useManageableIntegrationTypes } from "../lib/permissions";
import { installPopoverTestEnv, listSelectOptions } from "../lib/testPopoverEnv";
import { formStateFor, IntegrationFormFrame } from "./OrgIntegrationDescriptors";
import { ResourceRow } from "./OrgIntegrationUI";

beforeAll(installPopoverTestEnv);
afterEach(cleanup);

function row(canManage: boolean | undefined) {
  return (
    <ResourceRow
      typeKey="BUILD_ENV"
      name="conan"
      hasSecret={false}
      isActive
      onEdit={vi.fn()}
      onDelete={vi.fn()}
      onValidate={vi.fn()}
      isPendingDelete={false}
      isPendingValidate={false}
      organizationId={1}
      canManage={canManage}
    />
  );
}

describe("an organization integration row", () => {
  it("lets an organization manager change a row the server allows", () => {
    render(row(true));

    expect(screen.getByRole("button", { name: /Edit/ })).toBeInTheDocument();
    expect(screen.queryByText("Managed by the platform administrator")).not.toBeInTheDocument();
  });

  it("shows a platform-administered row to an organization manager without its controls", () => {
    render(row(false));

    expect(screen.getByText("conan")).toBeInTheDocument();
    expect(screen.getByText("Managed by the platform administrator")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Edit/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Validate/ })).not.toBeInTheDocument();
  });

  it("follows the organization's org_manage when the server sent no per-row decision", () => {
    render(row(undefined));

    expect(screen.getByRole("button", { name: /Edit/ })).toBeInTheDocument();
  });
});

describe("the new-integration type picker", () => {
  it("offers only the types the server lets this account create", async () => {
    (useManageableIntegrationTypes as ReturnType<typeof vi.fn>).mockReturnValue(["GITLAB", "VPN", "SLACK"]);
    render(
      <IntegrationFormFrame
        editing={null}
        form={formStateFor(null)}
        setForm={vi.fn()}
        onSave={vi.fn()}
        onCancel={vi.fn()}
        isPending={false}
        isComplete
      >
        <div />
      </IntegrationFormFrame>,
    );

    expect(await listSelectOptions(screen.getByRole("combobox", { name: "Type" }))).toEqual(["GitLab", "Slack", "VPN"]);
  });
});
