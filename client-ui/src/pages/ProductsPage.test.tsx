// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import { formatDateForUI } from "../lib/dateDisplay";
import type { ProductSummary } from "../types";
import ProductsPage from "./ProductsPage";

const DAY_MS = 24 * 60 * 60 * 1000;
let updated: string;

window.__AIST_ROUTES__ = {
  ui_users_path: "/users",
  ui_findings_path: "/findings",
  ui_pipelines_path: "/pipelines",
} as NonNullable<Window["__AIST_ROUTES__"]>;

vi.mock("../components/PermissionGate", () => ({ default: () => null }));
vi.mock("../components/ToastProvider", () => ({ useToast: () => ({ push: vi.fn() }) }));
vi.mock("../lib/mutations", () => ({ useUpdateProjectTags: () => ({ mutateAsync: vi.fn() }) }));
vi.mock("../lib/queries", () => ({
  useProjects: () => ({ data: [] }),
  useProductSummaries: () => ({
    data: [{
      projectId: 1, productId: 1, organizationId: 1, name: "Payments", tags: [], status: "active",
      findingsTotal: 0, findingsActive: 0, severity: { Critical: 0, High: 0, Medium: 0, Low: 0, Info: 0 },
      risk: { riskAccepted: 0, underReview: 0, mitigated: 0 },
      lastPipeline: { id: "run-1", status: "FINISHED", updated },
    }] as unknown as ProductSummary[],
    isLoading: false,
    isError: false,
  }),
}));

afterEach(cleanup);

it("shows how long ago a project last ran, and exactly when", () => {
  updated = new Date(Date.now() - 95 * DAY_MS).toISOString();
  render(<ProductsPage />, { wrapper: MemoryRouter });
  expect(screen.getByText("3 months ago")).toHaveAttribute("title", formatDateForUI(updated));
});
