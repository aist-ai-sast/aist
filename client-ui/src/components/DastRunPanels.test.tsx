// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import DastRunPanels, { DastRunChips } from "./DastRunPanels";
import type { DastRunDetail, DastRunSummary } from "../types";

let detail: DastRunDetail | null = null;
let loading = false;
let error: Error | null = null;
const refetch = vi.fn();

vi.mock("../lib/queries", () => ({
  usePipelineDastRun: () => ({ data: detail, isLoading: loading, isError: Boolean(error), error, refetch }),
}));

// Four analysed endpoints include two beyond the plan; legacy accounting must remain hidden.
const FULL = {
  runId: "11111111222233334444555555555555",
  runType: "deep",
  coverageUnit: "endpoint",
  discovered: 20,
  reachable: 10,
  analysed: 4,
  planned: 2,
  beyondPlan: 2,
  totalTokens: 1_000,
  modelCalls: 5,
  targetId: "fixture-target",
  standId: "fixture-stand",
  productFamily: "sample",
  tier: "test",
  targetHost: "api.example.test",
  scanStarted: "2024-01-01T10:00:00Z",
  scanFinished: "2024-01-01T11:00:05Z",
  durationSeconds: 3_605,
  analysedNames: ["api", "auth", "reports", "files"],
  beyondPlanNames: ["reports", "files"],
  tokens: {
    input_tokens: 100,
    output_tokens: 200,
    thinking_tokens: 50,
    cache_creation_tokens: 300,
    cache_read_tokens: 400,
  },
  tokenByPhase: [
    { key: "enumeration", name: "Enumeration", calls: 2, total_tokens: 400 },
    { key: "checks", calls: 3, total_tokens: 600 },
  ],
  tokenByAgentType: [{ key: "fixture-worker", agents: 2, calls: 5, total_tokens: 1_000 }],
  agents: 2,
  tokenAccountingConsistent: true,
};

function summary(overrides: Partial<DastRunSummary> = {}): DastRunSummary {
  return {
    runId: FULL.runId,
    runType: FULL.runType,
    coverageUnit: FULL.coverageUnit,
    discovered: FULL.discovered,
    reachable: FULL.reachable,
    analysed: FULL.analysed,
    planned: FULL.planned,
    beyondPlan: FULL.beyondPlan,
    ...overrides,
  };
}

beforeEach(() => {
  detail = FULL;
  loading = false;
  error = null;
  refetch.mockClear();
});
afterEach(cleanup);

describe("collapsed-row chips", () => {
  it("shows coverage and the beyond-plan warning without token usage", () => {
    render(<DastRunChips run={FULL} />);
    expect(screen.getByText("DAST · deep")).toBeInTheDocument();
    expect(screen.getByText("4 / 10 endpoints analysed")).toBeInTheDocument();
    expect(screen.queryByText(/tokens/i)).not.toBeInTheDocument();
    expect(screen.getByText("2 beyond plan")).toBeInTheDocument();
  });

  it("drops the chips whose numbers the report did not carry", () => {
    render(
      <DastRunChips
        run={summary({ runType: null, analysed: null, reachable: null, beyondPlan: null })}
      />,
    );
    expect(screen.getByText("DAST")).toBeInTheDocument();
    expect(screen.queryByText(/analysed/)).not.toBeInTheDocument();
    expect(screen.queryByText(/tokens/)).not.toBeInTheDocument();
    expect(screen.queryByText(/beyond plan/)).not.toBeInTheDocument();
  });

  it("hides the beyond-plan chip when the run stayed inside its plan", () => {
    render(<DastRunChips run={summary({ beyondPlan: 0 })} />);
    expect(screen.queryByText(/beyond plan/)).not.toBeInTheDocument();
  });

  it("keeps the beyond-plan chip without an analysed count", () => {
    render(<DastRunChips run={summary({ analysed: null, beyondPlan: 2 })} />);
    expect(screen.getByText("2 beyond plan")).toBeInTheDocument();
    expect(screen.queryByText(/units analysed|endpoints analysed/)).not.toBeInTheDocument();
  });

  it("uses the shared unit fallback when the provider omitted the unit", () => {
    render(<DastRunChips run={summary({ coverageUnit: null })} />);
    expect(screen.getByText("4 / 10 units analysed")).toBeInTheDocument();
  });
});

describe("expanded panels", () => {
  it("renders run coverage without exposing accounting supplied by an older response", () => {
    render(<DastRunPanels pipelineId="p1" />);
    expect(screen.getByText("fixture-stand")).toBeInTheDocument();
    expect(screen.getByText("api.example.test")).toBeInTheDocument();
    expect(screen.getByText("1h 0m 5s")).toBeInTheDocument();
    expect(screen.getByText("unit: endpoint")).toBeInTheDocument();
    expect(screen.getByText("Discovered")).toBeInTheDocument();
    expect(screen.getByText("Planned")).toBeInTheDocument();
    expect(screen.getByText("2 analysed beyond plan")).toBeInTheDocument();
    expect(screen.getByText("50% of discovered")).toBeInTheDocument();
    expect(screen.getByText("40% of reachable")).toBeInTheDocument();
    expect(screen.getByText("plan for this run")).toBeInTheDocument();
    expect(screen.queryByText(/token|model calls|accounting/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("tablist", { name: "Token breakdown" })).not.toBeInTheDocument();
  });

  it("marks the endpoints analysed beyond the plan", () => {
    render(<DastRunPanels pipelineId="p1" />);
    expect(screen.getByText("Endpoints analysed (4)")).toBeInTheDocument();
    const marked = screen.getAllByTitle("Analysed beyond the run plan");
    expect(marked.map((element) => element.textContent)).toEqual(["reports", "files"]);
  });

  it("filters the inventory and narrows it to the beyond-plan members", () => {
    render(<DastRunPanels pipelineId="p1" />);
    fireEvent.change(screen.getByLabelText("Filter analysed endpoints"), { target: { value: "auth" } });
    expect(screen.getByText("auth")).toBeInTheDocument();
    expect(screen.queryByText("reports")).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Filter analysed endpoints"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Beyond plan only (2)" }));
    expect(screen.getByText("reports")).toBeInTheDocument();
    expect(screen.queryByText("auth")).not.toBeInTheDocument();
  });
});

describe("optional blocks", () => {
  it("offers retry when run coverage could not be loaded", () => {
    detail = null;
    error = new Error("network unavailable");
    render(<DastRunPanels pipelineId="p1" />);
    expect(screen.getByRole("alert")).toHaveTextContent("Could not load run coverage");
    fireEvent.click(screen.getByRole("button", { name: "Retry loading coverage" }));
    expect(refetch).toHaveBeenCalledOnce();
  });

  it("renders nothing at all for a pipeline with no accepted report", () => {
    detail = null;
    const { container } = render(<DastRunPanels pipelineId="p1" />);
    expect(container).toBeEmptyDOMElement();
  });

  it("drops the coverage and inventory panels when the report carried neither block", () => {
    detail = {
      ...FULL,
      runType: null,
      coverageUnit: null,
      discovered: null,
      reachable: null,
      analysed: null,
      planned: null,
      beyondPlan: null,
      durationSeconds: null,
      productFamily: null,
      tier: null,
      targetHost: null,
      analysedNames: null,
      beyondPlanNames: null,
    };
    render(<DastRunPanels pipelineId="p1" />);
    // The run identity always survives; nothing else is invented.
    expect(screen.getByText("Run")).toBeInTheDocument();
    expect(screen.getByText("fixture-stand")).toBeInTheDocument();
    expect(screen.queryByText("Scan coverage")).not.toBeInTheDocument();
    expect(screen.queryByText("Agent token usage")).not.toBeInTheDocument();
    expect(screen.queryByText(/analysed \(/)).not.toBeInTheDocument();
    expect(screen.queryByText("—")).not.toBeInTheDocument();
  });

  it("keeps the coverage panel when only some stages were reported", () => {
    detail = { ...FULL, discovered: null, reachable: null, planned: null, beyondPlan: null };
    render(<DastRunPanels pipelineId="p1" />);
    expect(screen.getByText("Scan coverage")).toBeInTheDocument();
    expect(screen.getByText("Analysed")).toBeInTheDocument();
    expect(screen.queryByText("Discovered")).not.toBeInTheDocument();
    expect(screen.queryByText(/beyond plan/)).not.toBeInTheDocument();
  });
});
