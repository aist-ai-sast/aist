// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";

import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import React from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import QueueWorkbench from "./QueueWorkbench.jsx";
import { finishedRun, measure } from "./testRun.js";
import { installMatchMediaStub, installPopoverTestEnv } from "../../lib/testPopoverEnv";

let container;
let view;
let orderingChanged;

beforeEach(() => {
  installMatchMediaStub();
  installPopoverTestEnv();
  orderingChanged = vi.fn();
  view = render(null);
  container = view.container;
});

afterEach(cleanup);

function show(ordering = "", run = finishedRun()) {
  view.rerender(
    <QueueWorkbench run={run} ordering={ordering} onOrderingChange={orderingChanged} onCommand={vi.fn()} />,
  );
}

const jobTitles = () =>
  Array.from(container.querySelectorAll("[data-job-id]"), (row) => row.getAttribute("data-job-id"));

it("asks the server for the token order and shows the rows in the order it returns", () => {
  show();
  fireEvent.click(within(container.querySelector(".ant-table-thead")).getByText("Tokens"));
  expect(orderingChanged).toHaveBeenLastCalledWith("tokens");

  const served = finishedRun();
  const [login, headers, upload] = served.page.items;
  served.page.items = [headers, upload, login];
  show("-tokens", served);
  const header = within(container.querySelector(".ant-table-thead")).getByText("Tokens").closest("th");
  expect(header).toHaveAttribute("aria-sort", "descending");
  expect(jobTitles()).toEqual(["job-headers", "job-upload", "job-login"]);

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
  const run = finishedRun();
  run.page.presentation.phases[0].remaining = measure("open", "Remaining in phase", 0);
  show("", run);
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
