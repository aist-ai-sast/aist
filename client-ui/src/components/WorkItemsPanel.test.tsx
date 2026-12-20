// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";

import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { WorkItemLink } from "../types";
import WorkItemsPanel from "./WorkItemsPanel";

const pushToast = vi.fn();
const createMutate = vi.fn();
const deleteMutate = vi.fn();
const updateMutate = vi.fn();

const issue: WorkItemLink = {
  id: 7,
  externalKey: "SEC-7",
  externalUrl: "https://jira.example.com/browse/SEC-7",
  title: "Existing linked issue",
  statusCategory: "OPEN",
  providerName: null,
  providerType: null,
  provider: null,
};
let mockWorkItems: WorkItemLink[] = [];

vi.mock("../lib/queries", () => ({
  useWorkItems: () => ({ data: mockWorkItems, isLoading: false }),
}));

vi.mock("../lib/mutations", () => ({
  useCreateWorkItem: () => ({ mutate: createMutate, isPending: false }),
  useDeleteWorkItem: () => ({ mutate: deleteMutate, isPending: false }),
  useUpdateWorkItem: () => ({ mutate: updateMutate, isPending: false }),
}));

vi.mock("./ToastProvider", () => ({
  useToast: () => ({ push: pushToast }),
}));

afterEach(() => {
  cleanup();
});

describe("WorkItemsPanel", () => {
  beforeEach(() => {
    mockWorkItems = [];
    vi.clearAllMocks();
  });

  it("hides Link issue button and delete button for read-only users", () => {
    mockWorkItems = [issue];

    const web = issue.externalUrl;
    const trackerText = "data:text/plain,tracker";
    mockWorkItems.push({ ...issue, id: 8, externalUrl: trackerText, provider: 3 });
    render(<WorkItemsPanel findingId={42} projectActions={[]} />);
    expect(screen.getByRole("link", { name: web })).toHaveAttribute("href", web);
    expect(screen.getByText(trackerText).closest("a")).toBeNull();

    expect(screen.queryByRole("button", { name: "+ Link issue" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove work item" })).not.toBeInTheDocument();
  });

  it("creates a manual work item link with trimmed fields and resets the form on success", () => {
    createMutate.mockImplementation((_payload, options) => {
      options?.onSuccess?.();
    });

    render(<WorkItemsPanel findingId={42} projectActions={["finding_edit"]} />);

    fireEvent.click(screen.getByRole("button", { name: "+ Link issue" }));
    fireEvent.change(screen.getByPlaceholderText("Issue URL (required)"), {
      target: { value: "  https://jira.example.com/browse/SEC-42  " },
    });
    fireEvent.change(screen.getByPlaceholderText("Key (e.g. PROJ-42)"), {
      target: { value: "  SEC-42  " },
    });
    fireEvent.change(screen.getByPlaceholderText("Title (optional)"), {
      target: { value: "  Fix SQL injection  " },
    });

    fireEvent.click(screen.getByRole("button", { name: "Add" }));

    expect(createMutate).toHaveBeenCalledWith(
      {
        external_url: "https://jira.example.com/browse/SEC-42",
        external_key: "SEC-42",
        title: "Fix SQL injection",
      },
      expect.objectContaining({
        onSuccess: expect.any(Function),
        onError: expect.any(Function),
      }),
    );
    expect(pushToast).toHaveBeenCalledWith("Work item linked.", "success");
    expect(screen.queryByPlaceholderText("Issue URL (required)")).not.toBeInTheDocument();
  });

  it("removes an existing work item link", () => {
    mockWorkItems = [issue];
    deleteMutate.mockImplementation((linkId, options) => {
      mockWorkItems = mockWorkItems.filter((item) => item.id !== linkId);
      options?.onSuccess?.();
    });

    const view = render(<WorkItemsPanel findingId={42} projectActions={["finding_edit"]} />);

    const list = screen.getByRole("list");
    expect(within(list).getByText("SEC-7")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Remove work item" }));

    expect(deleteMutate).toHaveBeenCalledWith(
      7,
      expect.objectContaining({
        onSuccess: expect.any(Function),
        onError: expect.any(Function),
      }),
    );
    view.rerender(<WorkItemsPanel findingId={42} projectActions={["finding_edit"]} />);
    expect(screen.getByText("No linked work items.")).toBeInTheDocument();
  });
});
