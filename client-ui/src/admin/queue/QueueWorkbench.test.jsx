// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";

import { act, cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { mount } from "./index.jsx";
import { installMatchMediaStub, installPopoverTestEnv } from "../../lib/testPopoverEnv";

const measure = (id, label, value, selection = {}, extra = {}) => ({ id, label, value, selection, help: "", icon: "", ...extra });
const split = (accepted, discarded, running = 0) => ({ total: accepted + discarded + running, accepted, discarded, running });

/**
 * A finished run as the queue read API serves it, each row titled: one job retried, one completed
 * first time, one the run never reached.
 */
function finishedRun() {
  const retried = {
    item_id: "job-login", title: "Probe the login form", type: "job", status: "completed", phase: "2",
    attempt: 2, session_count: 2, actions: [],
    tokens: split(1_200_000, 300_000),
    sessions: [
      { session_id: "s-1", attempt: 1, outcome: "rejected", usage: { calls: 4 } },
      { session_id: "s-2", attempt: 2, outcome: "accepted", usage: { calls: 7 } },
    ],
    presentation: { facets: { spend: ["retried"] } },
  };
  const settled = {
    item_id: "job-headers", title: "Check security headers", type: "job", status: "completed", phase: "2",
    attempt: 1, session_count: 1, actions: [], tokens: split(400_000, 0),
    sessions: [{ session_id: "s-3", attempt: 1, outcome: "accepted", usage: { calls: 3 } }],
    presentation: { facets: {} },
  };
  const unreached = {
    item_id: "job-upload", title: "Try the upload endpoint", type: "job", status: "pending", phase: "2",
    attempt: 0, session_count: 0, actions: [], tokens: split(0, 0), sessions: [],
    presentation: { facets: { not_run: ["run_ended"] } },
  };
  const spend = {
    unit: "tokens", ...split(1_600_000, 300_000), retried_jobs: 1, unaccepted_jobs: 0,
    measures: [
      measure("total", "Tokens", 1_900_000),
      measure("discarded", "Discarded", 300_000),
      measure("retried", "Retried jobs", 1, { spend: "retried" }),
    ],
  };
  return {
    descriptor: {
      run_actions: [],
      vocabulary: {
        status: [measure("completed", "Completed"), measure("pending", "Pending")],
        phase: [measure("2", "Application checks")],
        kind: [measure("job", "Job")],
        contract: [],
        attempt_outcome: [
          measure("accepted", "Accepted", null, {}, { severity: "good" }),
          measure("rejected", "Rejected", null, {}, { severity: "bad" }),
        ],
      },
    },
    page: {
      revision: 9, total: 3, mutations_frozen: true,
      // The server's order for `-tokens`: the page shows rows exactly as they arrive.
      items: [retried, settled, unreached],
      presentation: {
        default_phase_id: "2", active_item_ids: [], control_item_ids: [], counts: [], groups: [], collections: [],
        spend,
        phases: [{
          id: "2", label: "Application checks", active: false, indicators: [], counts: [], results: [], groups: [],
          collections: [], total_label: "3 jobs · 0 technical",
          remaining: measure("open", "Remaining in phase", 0, { remaining: "open" }),
          not_run: measure("not_run", "Unfinished — run ended", 1, { not_run: "run_ended" }),
          spend,
        }],
      },
    },
  };
}

let container;
let view;
let orderingChanged;

beforeEach(() => {
  installMatchMediaStub();
  installPopoverTestEnv();
  container = document.createElement("div");
  document.body.appendChild(container);
  orderingChanged = vi.fn();
  view = mount(container, { submit: vi.fn(), dialogChanged: vi.fn(), orderingChanged, canOperate: false });
});

afterEach(() => {
  act(() => view.destroy());
  container.remove();
  cleanup();
});

function show(ordering = "") {
  act(() => view.update({ ...finishedRun(), ordering }));
}

const jobTitles = () =>
  Array.from(container.querySelectorAll("[data-job-id]"), (row) => row.getAttribute("data-job-id"));

it("asks the server for the token order and shows the rows in the order it returns", () => {
  show();
  fireEvent.click(within(container.querySelector(".ant-table-thead")).getByText("Tokens"));
  expect(orderingChanged).toHaveBeenLastCalledWith("tokens");

  show("-tokens");
  const header = within(container.querySelector(".ant-table-thead")).getByText("Tokens").closest("th");
  expect(header).toHaveAttribute("aria-sort", "descending");
  expect(jobTitles()).toEqual(["job-login", "job-headers", "job-upload"]);

  fireEvent.click(header);
  expect(orderingChanged).toHaveBeenLastCalledWith("");
});

it("shows each job's tokens with what its discarded attempts spent", () => {
  show();
  const login = container.querySelector('[data-job-id="job-login"]');
  expect(within(login).getByText("1.5M")).toBeInTheDocument();
  expect(within(login).getByText("+300k discarded")).toBeInTheDocument();
  // The bar is the row's own split: 1.2M of its 1.5M were accepted, 0.3M discarded.
  expect(login.querySelector(".wb-token-accepted").style.width).toBe("80%");
  expect(login.querySelector(".wb-token-rejected").style.width).toBe("20%");
  const headers = container.querySelector('[data-job-id="job-headers"]');
  expect(within(headers).queryByText(/discarded/)).not.toBeInTheDocument();
});

it("offers no choice for a measure that names no rows", () => {
  act(() => {
    const run = finishedRun();
    run.page.presentation.phases[0].remaining = measure("open", "Remaining in phase", 0);
    view.update({ ...run, ordering: "" });
  });
  expect(screen.getByText("Remaining in phase").closest("button")).toBeDisabled();
  expect(jobTitles()).toEqual(["job-login", "job-headers", "job-upload"]);
});

it("narrows the table to the retried jobs from the phase's token spend", () => {
  show();
  const phaseSpend = screen.getByRole("group", { name: "Phase 2 token spend" });
  expect(within(phaseSpend).getByText("Discarded").closest("button")).toBeNull();
  fireEvent.click(within(phaseSpend).getByText("Retried jobs").closest("button"));
  expect(jobTitles()).toEqual(["job-login"]);
  // The status filter names the chosen measure the way the summary does.
  expect(container.querySelector(".ant-select-selection-item")).toHaveTextContent("Retried jobs");
});

it("lists the work a finished run left unfinished", () => {
  show();
  fireEvent.click(screen.getByText("Unfinished — run ended").closest("button"));
  expect(jobTitles()).toEqual(["job-upload"]);
});

it("shows how each of a job's attempts ended in its details", () => {
  show();
  fireEvent.click(screen.getByRole("button", { name: "Probe the login form" }));
  const attempts = screen.getByRole("region", { name: "Attempts" });
  const [first, second] = attempts.querySelectorAll("[data-attempt]");
  expect(within(first).getByText("Attempt 1")).toBeInTheDocument();
  expect(within(first).getByText("Rejected")).toBeInTheDocument();
  expect(within(second).getByText("Attempt 2")).toBeInTheDocument();
  expect(within(second).getByText("Accepted")).toBeInTheDocument();
});
