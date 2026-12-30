// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ReproductionStep } from "../types";
import StepsToReproduce from "./StepsToReproduce";

afterEach(() => {
  cleanup();
});

const COMMAND = "for id in 1 2; do\n  curl -s \"$BASE/api/invoices/$id\"\ndone";
const STEPS: ReproductionStep[] = [
  { action: "Open the site as a customer.", request: "", response: "", meaning: "" },
  {
    action: "Read another customer's invoice.",
    request: COMMAND,
    response: '{"owner": "B"}\nExpected: 1. not a label',
    meaning: "The invoice belongs to customer B.",
  },
];

describe("StepsToReproduce", () => {
  it("shows every part a step states, and none it leaves blank", () => {
    render(<StepsToReproduce steps={STEPS} text="unused" />);

    expect(screen.getAllByRole("listitem")).toHaveLength(2);
    for (const label of ["Request", "Response", "What this means"]) expect(screen.getAllByText(label)).toHaveLength(1);
    expect(screen.getByText("The invoice belongs to customer B.")).toBeInTheDocument();
    expect(screen.getByText((_, node) => node?.tagName === "PRE" && node.textContent === STEPS[1].response)).toBeInTheDocument();
  });

  it("copies the command exactly as it is to be run", () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    render(<StepsToReproduce steps={STEPS} />);

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));

    expect(writeText).toHaveBeenCalledWith(COMMAND);
  });

  it("names what was missing to verify the finding, also beside plain text", () => {
    render(<StepsToReproduce text="Sign in, then open the invoice." missing={["An administrator account"]} />);

    expect(screen.getByText(/Sign in, then open/)).toBeInTheDocument();
    expect(screen.getByText("Missing for full verification")).toBeInTheDocument();
    expect(screen.getByText("An administrator account")).toBeInTheDocument();
  });

  it("says so when no steps were reported", () => {
    render(<StepsToReproduce />);

    expect(screen.getByText("No steps to reproduce were reported.")).toBeInTheDocument();
    expect(screen.queryByText("Missing for full verification")).not.toBeInTheDocument();
  });
});
