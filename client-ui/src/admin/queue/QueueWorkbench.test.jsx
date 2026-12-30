// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";

import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import React from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { QueuePermission } from "./QueueActions.jsx";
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
  const phaseSpend = screen.getByRole("group", { name: "Application checks token spend" });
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

const heading = (id, label) => ({ id, label, help: "", icon: "check", severity: "good" });

/** The place of a card where DAST puts how the job ran, and the row's fields it declares for it. */
const ATTEMPTS_SECTION = {
  title: "",
  groups: [{ heading: heading("attempts", "How it ran"), total: 1, display: "open", row_fields: "attempts", entries: [] }],
};
const ATTEMPTS_FIELDS = {
  attempts: [
    { name: "session_count", label: "Sessions so far", kind: "text", vocabulary: "" },
    { name: "sessions", label: "Attempts", kind: "sessions", vocabulary: "" },
  ],
};

it("shows how each of a job's attempts ended in its details", () => {
  const run = finishedRun();
  run.page.items[0].presentation.sections = [ATTEMPTS_SECTION];
  run.descriptor.card_fields = ATTEMPTS_FIELDS;
  show("", run);
  fireEvent.click(screen.getByRole("button", { name: "Probe the login form" }));
  const attempts = screen.getByRole("region", { name: "Attempts" });
  const [first, second] = attempts.querySelectorAll("[data-attempt]");
  expect(within(first).getByText("Attempt 1")).toBeInTheDocument();
  expect(within(first).getByText("Rejected")).toBeInTheDocument();
  expect(within(second).getByText("Attempt 2")).toBeInTheDocument();
  expect(within(second).getByText("Accepted")).toBeInTheDocument();
});

const openJob = (id, name) =>
  fireEvent.click(within(container.querySelector(`[data-job-id="${id}"]`)).getByText(name));

const drawerSection = (name) => within(screen.getByRole("region", { name }));

const showSections = (...sections) => {
  const run = finishedRun();
  run.page.items[1].presentation.sections = sections;
  show("", run);
  openJob("job-headers", "Check security headers");
};

it("shows a card as DAST lays it out: the note first, the rest folded, the row's fields where it names them", () => {
  const run = finishedRun();
  run.page.items[1].presentation.sections = [
    {
      title: "Header check",
      subtitle: "https://app.example.test",
      tags: [heading("inconclusive", "Inconclusive")],
      groups: [
        {
          heading: { ...heading("missing", "Missing for full verification"), severity: "attention" },
          display: "note",
          entries: [{ id: "m", title: "", facts: [{ label: "", text: "VPN access: every page answers 403.", links: [] }] }],
        },
        {
          heading: heading("conclusion", "Full conclusion"),
          display: "closed",
          entries: [{ id: "c", title: "", facts: [{ label: "", text: "Nothing answered.", links: [] }] }],
        },
      ],
    },
    ATTEMPTS_SECTION,
  ];
  run.descriptor.card_fields = ATTEMPTS_FIELDS;
  run.page.items[1].session_count = 1;
  show("", run);
  openJob("job-headers", "Check security headers");

  const note = screen.getByRole("note", { name: "Missing for full verification" });
  expect(note).toHaveClass("ant-alert-warning");
  expect(note).toHaveTextContent("VPN access: every page answers 403.");
  expect(screen.queryByText("Nothing answered.")).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("Full conclusion"));
  expect(screen.getByText("Nothing answered.")).toBeInTheDocument();
  expect(drawerSection("Attempts").getByText("Attempt 1")).toBeInTheDocument();
  expect(screen.getByText("Sessions so far")).toBeInTheDocument();
});

it("offers an action DAST keeps to the card there and not in the list", () => {
  const run = finishedRun();
  run.descriptor.action_catalog = {
    rerun: { title: "Run again", verb: "Run this check again", icon: "refresh", in_list: false },
    cancel: { title: "Cancel", verb: "Cancel this work", icon: "ban" },
  };
  run.page.items[1].actions = ["rerun", "cancel"].map((name) => ({ name, method: "POST", href: `runs/r/queue/job-headers/${name}`, fields: [] }));
  view.rerender(
    <QueuePermission.Provider value={true}>
      <QueueWorkbench run={run} ordering="" onOrderingChange={orderingChanged} onCommand={vi.fn()} />
    </QueuePermission.Provider>,
  );

  const row = within(container.querySelector('[data-job-id="job-headers"]'));
  expect(row.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
  expect(row.queryByRole("button", { name: "Run again" })).not.toBeInTheDocument();
  openJob("job-headers", "Check security headers");
  expect(screen.getByRole("button", { name: "Run again" })).toBeInTheDocument();
});

it("lays out the card sections DAST describes and opens the rows they name", () => {
  showSections({
    title: "Outcome of the pass",
    groups: [
      {
        heading: heading("kept", "Kept"),
        total: 7,
        display: "open",
        entries: [
          {
            id: "q1",
            title: "Is the login form throttled?",
            facts: [
              { label: "Reason", text: "Ten failures were accepted.", links: [] },
              {
                label: "Related",
                text: "",
                links: [
                  { item_id: "job-login", label: "Execute plan row LOGIN" },
                  { item_id: "job-gone", label: "A row outside this page" },
                  { item_id: "job-upload", label: "" },
                ],
              },
            ],
          },
        ],
      },
    ],
  });

  const section = drawerSection("Outcome of the pass");
  expect(section.getByText("Kept")).toBeInTheDocument();
  expect(section.getByText("7")).toBeInTheDocument();
  expect(section.queryByText("Ten failures were accepted.")).not.toBeInTheDocument();
  fireEvent.click(section.getByText("Is the login form throttled?"));
  expect(section.getByText("Ten failures were accepted.")).toBeInTheDocument();
  expect(section.getByText(/A row outside this page/)).toBeInTheDocument();
  expect(section.queryByRole("button", { name: /A row outside this page/ })).not.toBeInTheDocument();
  expect(section.getByRole("button", { name: "job-upload" })).toBeInTheDocument();

  fireEvent.click(section.getByRole("button", { name: "Execute plan row LOGIN" }));
  expect(screen.getByRole("heading", { name: "Probe the login form" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Back" }));
  expect(screen.getByRole("heading", { name: "Check security headers" })).toBeInTheDocument();
});

it("keeps the groups in DAST's order and shows an untitled entry without a click", () => {
  const entry = (id, text, title = "") => ({ id, title, facts: [{ label: "Reason", text, links: [] }] });
  showSections({
    title: "Why this check",
    groups: [
      { heading: heading("added", "Added"), display: "open", entries: [entry("a", "first text", "First")] },
      { heading: heading("waiting", "Waiting"), display: "closed", entries: [entry("b", "second text", "Second")] },
      { heading: null, entries: [entry("c", "A closing note.")] },
    ],
  });

  const section = drawerSection("Why this check");
  expect(section.getByText("First")).toBeInTheDocument();
  expect(section.queryByText("Second")).not.toBeInTheDocument();
  const note = section.getByText("A closing note.");
  expect(section.getByText("Waiting").compareDocumentPosition(note)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
});

it("does not open another entry when the one being read leaves the card", () => {
  const entry = (id, title, text) => ({ id, title, facts: [{ label: "Reason", text, links: [] }] });
  const [first, second] = [entry("a", "First", "first text"), entry("b", "Second", "second text")];
  const cardOf = (...entries) => {
    const run = finishedRun();
    run.page.items[1].presentation.sections = [
      { title: "Outcome", groups: [{ heading: null, total: entries.length, entries }] },
    ];
    return run;
  };
  show("", cardOf(first, second));
  openJob("job-headers", "Check security headers");
  fireEvent.click(drawerSection("Outcome").getByText("First"));
  expect(drawerSection("Outcome").getByText("first text")).toBeInTheDocument();

  show("", cardOf(second));
  expect(drawerSection("Outcome").getByText("Second")).toBeInTheDocument();
  expect(drawerSection("Outcome").queryByText("second text")).not.toBeInTheDocument();
});

it("counts the whole command history of a row whose oldest commands were cut", () => {
  const run = finishedRun();
  Object.assign(run.page.items[1], { history: [{ action: "edit" }], history_total: 40 });
  show("", run);
  openJob("job-headers", "Check security headers");
  expect(screen.getByRole("tab", { name: /History · 40/ })).toBeInTheDocument();
});
