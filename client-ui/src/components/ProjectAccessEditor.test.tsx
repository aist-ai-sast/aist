// @vitest-environment jsdom
import { useState } from "react";
import type { RoleByProject } from "../lib/orgMembers";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import { membershipOptions, projectOption } from "../lib/testMembershipOptions";
import ProjectAccessEditor from "./ProjectAccessEditor";

const PROJECTS = [projectOption(1, "payments-api"), projectOption(2, "web-frontend")];
const { roles } = membershipOptions(PROJECTS);

afterEach(() => {
  cleanup();
});

function Draft({ projects = PROJECTS }: { projects?: typeof PROJECTS }) {
  const [draft, setDraft] = useState<RoleByProject>({});
  return <ProjectAccessEditor roles={roles} projects={projects} roleByProject={draft}
    onSetRole={(id, role) => setDraft((current) => ({ ...current, [id]: role }))} />;
}

function accessFor(project: string) {
  return screen.getByRole("combobox", { name: "Access for " + project });
}

function chooseOption(trigger: HTMLElement, optionName: string) {
  fireEvent.click(trigger);
  fireEvent.click(screen.getByRole("option", { name: optionName }));
}

describe("ProjectAccessEditor", () => {
  it.each(["Writer", "Owner"])("shows a draft %s grant on the selected project only", (role) => {
    render(<Draft />);
    chooseOption(accessFor("payments-api"), role);
    expect(accessFor("payments-api").textContent).toContain(role);
    expect(accessFor("web-frontend").textContent).toContain("No access");
  });

  it("displays a draft revocation even when an existing grant was loaded", () => {
    render(<Draft projects={[projectOption(1, "payments-api", { role_id: 2 })]} />);
    expect(accessFor("payments-api").textContent).toContain("Writer");
    chooseOption(accessFor("payments-api"), "No access");
    expect(accessFor("payments-api").textContent).toContain("No access");
  });

  it("filters projects by search", () => {
    render(<ProjectAccessEditor roles={roles} projects={PROJECTS} roleByProject={{}} onSetRole={vi.fn()} />);
    fireEvent.change(screen.getByPlaceholderText("Search projects..."), { target: { value: "web" } });
    expect(screen.queryByText("payments-api")).toBeNull();
    expect(screen.getByText("web-frontend")).toBeTruthy();
  });

  it("applies a role to all visible selected projects", async () => {
    render(<Draft />);
    fireEvent.click(screen.getByRole("checkbox", { name: "Select all visible projects" }));
    chooseOption(screen.getByRole("combobox", { name: "Bulk role" }), "Maintainer");
    fireEvent.click(screen.getByText("Apply to selected"));
    await waitFor(() => expect(accessFor("web-frontend").textContent).toContain("Maintainer"));
    expect(accessFor("payments-api").textContent).toContain("Maintainer");
  });

  it("requires a common role after adding a project without Owner access to the selection", async () => {
    render(<Draft projects={[projectOption(1, "payments-api", { role_ids: [5, 2] }), PROJECTS[1]]} />);
    fireEvent.click(screen.getByRole("checkbox", { name: "Select web-frontend" }));
    const bulk = screen.getByRole("combobox", { name: "Bulk role" });
    chooseOption(bulk, "Owner");
    fireEvent.click(screen.getByRole("checkbox", { name: "Select payments-api" }));
    const apply = screen.getByRole("button", { name: "Apply to selected" });
    expect(apply).toHaveProperty("disabled", true);
    chooseOption(bulk, "Writer");
    fireEvent.click(apply);
    await waitFor(() => expect(accessFor("payments-api").textContent).toContain("Writer"));
    expect(accessFor("web-frontend").textContent).toContain("Writer");
  });

  it("shows the current role as the selected label, not just a placeholder", () => {
    render(<ProjectAccessEditor roles={roles} projects={PROJECTS} roleByProject={{ 1: 4 }} onSetRole={vi.fn()} />);
    const [paymentsRow] = screen.getAllByRole("combobox");
    expect(paymentsRow.textContent).toContain("Owner");
  });

  it("stops bulk changes when a row reports a failure so later successes cannot hide the error", async () => {
    const onSetRole = vi.fn().mockResolvedValue(false);
    render(<ProjectAccessEditor roles={roles} projects={PROJECTS} roleByProject={{}} onSetRole={onSetRole} />);
    fireEvent.click(screen.getByRole("checkbox", { name: "Select all visible projects" }));
    fireEvent.click(screen.getByRole("button", { name: "Apply to selected" }));
    await waitFor(() => expect(screen.getByRole("checkbox", { name: "Select all visible projects" })).toHaveProperty("disabled", false));
    expect(onSetRole).toHaveBeenCalledTimes(1);
    expect(onSetRole).toHaveBeenCalledWith(1, null);
  });

  it("applies bulk changes one at a time, not as an unbounded fan-out of concurrent calls", async () => {
    // Regression test: "select all" + bulk apply used to fire one onSetRole
    // call per row synchronously via Array.forEach, with no concurrency limit
    // and no way to block further input before the first request even
    // resolved. It must now await each call before starting the next.
    const inFlight: number[] = [];
    const completed: number[] = [];
    let releaseFirst!: () => void;
    const onSetRole = vi.fn((projectId: number) => {
      inFlight.push(projectId);
      if (inFlight.length === 1) {
        return new Promise<void>((resolve) => {
          releaseFirst = () => {
            completed.push(projectId);
            resolve();
          };
        });
      }
      completed.push(projectId);
      return Promise.resolve();
    });

    render(<ProjectAccessEditor roles={roles} projects={PROJECTS} roleByProject={{}} onSetRole={onSetRole} />);
    fireEvent.click(screen.getAllByRole("checkbox")[0]);
    const combos = screen.getAllByRole("combobox");
    chooseOption(combos[combos.length - 1], "Maintainer");
    fireEvent.click(screen.getByText("Apply to selected"));

    // Only the first call has fired; the second must wait for it. Row
    // controls are disabled immediately, before the first promise resolves.
    expect(inFlight).toEqual([1]);
    expect(screen.getAllByRole("checkbox").every((el) => (el as HTMLInputElement).disabled)).toBe(true);

    releaseFirst();
    await waitFor(() => expect(completed).toEqual([1, 2]));
    await waitFor(() => expect(screen.getAllByRole("checkbox").every((el) => (el as HTMLInputElement).disabled)).toBe(false));
  });

  it("disables unavailable roles from the project response", () => {
    const onSetRole = vi.fn();
    const projects = [projectOption(1, "payments-api", { role_ids: [5, 2] })];
    render(<ProjectAccessEditor roles={roles} projects={projects} roleByProject={{}} onSetRole={onSetRole} />);
    const [paymentsRow] = screen.getAllByRole("combobox");
    fireEvent.click(paymentsRow);

    expect(screen.getByRole("option", { name: "Reader" }).getAttribute("aria-disabled")).not.toBe("true");
    expect(screen.getByRole("option", { name: "Writer" }).getAttribute("aria-disabled")).not.toBe("true");
    expect(screen.getByRole("option", { name: "Maintainer" }).getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByRole("option", { name: "Owner" }).getAttribute("aria-disabled")).toBe("true");

    fireEvent.click(screen.getByRole("option", { name: "Maintainer" }));
    expect(onSetRole).not.toHaveBeenCalled();
  });

  it("renders a malicious project name as literal text, not markup", () => {
    const xssName = "<script>alert(1)</script>";
    render(
      <ProjectAccessEditor roles={roles}
        projects={[projectOption(1, xssName)]}
        roleByProject={{}}
        onSetRole={vi.fn()}
      />,
    );

    const nameNode = screen.getByText(xssName);
    expect(nameNode.textContent).toBe(xssName);
    expect(document.querySelector("script")).toBeNull();
    expect(screen.getByRole("checkbox", { name: `Select ${xssName}` }).getAttribute("aria-label")).toBe(`Select ${xssName}`);
  });
});
