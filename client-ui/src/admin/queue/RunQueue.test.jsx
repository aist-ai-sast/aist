// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { AxiosError } from "axios";
import React from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { apiClient } from "../../lib/api";
import { installMatchMediaStub, installPopoverTestEnv } from "../../lib/testPopoverEnv";
import RunQueue from "./RunQueue.jsx";
import { finishedRun } from "./testRun.js";

const EARLIER = "2026-01-01T00:00:00Z";
/** When AIST took a Refresh or stored a command's answer: after EARLIER, before LATER. */
const ASKED = "2026-01-01T00:00:30Z";
const LATER = "2026-01-01T00:01:00Z";

const originalAdapter = apiClient.defaults.adapter;
let reads;
let server;
let visibility;

/** The read API's answer at one revision, for a run still going unless `finished`. */
function queueAt(revision, { finished = false, ...overrides } = {}) {
  const { descriptor, page } = finishedRun();
  const cancel = {
    name: "cancel",
    fields: [{ name: "reason", label: "Reason", type: "text", required: true, renderable: true, max_length: 100 }],
  };
  return {
    available: true, reading: false, stale: false, overdue: false, refresh_seconds: 60,
    fetched_at: new Date().toISOString(),
    descriptor: {
      ...descriptor,
      capabilities: ["queue:control"],
      action_catalog: { cancel: { title: "Cancel job", verb: "Cancel this job" } },
    },
    page: {
      ...page,
      revision,
      mutations_frozen: finished,
      items: page.items.map((item) => ({ ...item, actions: [cancel] })),
    },
    ...overrides,
  };
}

const unavailable = (fetchedAt) => ({
  available: false, reading: false, stale: false, overdue: false, refresh_seconds: 60, fetched_at: fetchedAt,
  unavailable: { code: "TOKEN_REJECTED", detail: "The gateway turned the token down." },
});

const applied = (before) => ({
  state: "done", done: true, accepted: true, answered_at: ASKED, refusal: {},
  receipt: { before_revision: before, revision: before + 1 },
});
const refusedAs = (code, message) => ({
  state: "done", done: true, accepted: false, answered_at: ASKED, receipt: {}, refusal: { code, message },
});
const pending = { state: "queued", done: false, answered_at: null };

const ok = (data) => ({ status: 200, data });
const refused = (status, data = "") => ({ status, data });
const NEVER = Symbol("never");

/** Delivers one server answer the way axios would; `NEVER` stays pending until the request is aborted. */
function deliver(config, answer) {
  if (answer === NEVER)
    return new Promise((_, reject) => {
      config.signal?.addEventListener("abort", () => reject(new AxiosError("aborted", undefined, config)));
    });
  const response = { ...answer, statusText: "", headers: {}, config };
  if (answer.status < 400) return Promise.resolve(response);
  return Promise.reject(new AxiosError("refused", undefined, config, undefined, response));
}

function respond(config) {
  if (config.url === "/refresh/") return server.refresh();
  if (config.url === "/command/") return refused(202, { state: "queued" });
  if (config.url.startsWith("/command/")) return server.outcome(config.url);
  reads.push(config.url);
  return server.read(config.url);
}

/** Lets time pass, then lets React render what the last answer brought. */
const wait = async (ms) => {
  await act(() => vi.advanceTimersByTimeAsync(ms));
  await act(() => vi.advanceTimersByTimeAsync(10));
};
const setVisibility = async (state) => {
  visibility = state;
  document.dispatchEvent(new Event("visibilitychange", { bubbles: true }));
  await wait(50);
};
const refreshButton = () => screen.getByRole("button", { name: /Refresh/ });
const clickRefresh = async () => {
  fireEvent.click(refreshButton());
  await wait(50);
};
const tokensHeader = () => screen.getByRole("columnheader", { name: "Tokens" });
const sortByTokens = async () => {
  fireEvent.click(tokensHeader());
  await wait(50);
};

async function openCommand(jobId) {
  const row = document.querySelector(`[data-job-id="${jobId}"]`);
  fireEvent.click(within(row).getByRole("button", { name: "Cancel job" }));
  await wait(50);
}
const typeReason = (text) => fireEvent.change(screen.getByLabelText("Reason"), { target: { value: text } });
async function sendCommand(jobId) {
  await openCommand(jobId);
  typeReason("Out of scope");
  fireEvent.click(screen.getByRole("button", { name: "Cancel this job" }));
  await wait(500);
}

async function open() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RunQueue queueUrl="/queue/" refreshUrl="/refresh/" commandUrl="/command/"
        outcomeUrl="/command/REQUEST_ID/" orderingParam="ordering" canOperate />
    </QueryClientProvider>,
  );
  await wait(50);
}

beforeEach(() => {
  vi.useFakeTimers();
  installMatchMediaStub();
  installPopoverTestEnv();
  vi.spyOn(AbortSignal, "timeout").mockImplementation((ms) => {
    const controller = new AbortController();
    setTimeout(() => controller.abort(), ms);
    return controller.signal;
  });
  visibility = "visible";
  vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);
  reads = [];
  server = {
    read: () => ok(queueAt(1)),
    refresh: () => refused(202, { requested_at: ASKED }),
    outcome: () => ok(pending),
  };
  apiClient.defaults.adapter = (config) => deliver(config, respond(config));
});

afterEach(() => {
  cleanup();
  apiClient.defaults.adapter = originalAdapter;
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it("shows what changed in the run without the operator asking", async () => {
  await open();
  expect(screen.getByText("revision 1")).toBeInTheDocument();

  server.read = () => ok(queueAt(2));
  await wait(10_000);
  expect(screen.getByText("revision 2")).toBeInTheDocument();
  expect(screen.getByText("Updated: revision 2.")).toBeInTheDocument();
});

it("shows the queue once a worker has read it for the first time", async () => {
  server.read = () => ok({ available: false, reading: true, stale: false, overdue: false, fetched_at: null });
  await open();
  expect(screen.getByText("reading the queue…")).toBeInTheDocument();

  server.read = () => ok(queueAt(1));
  await wait(3_000);
  expect(screen.getByText("revision 1")).toBeInTheDocument();
});

it("says so when the first read of the queue never comes", async () => {
  server.read = () => ok({ available: false, reading: true, stale: false, overdue: true, fetched_at: null });
  await open();
  expect(screen.getByText("the gateway has not been read yet")).toBeInTheDocument();
  expect(screen.queryByText("reading the queue…")).not.toBeInTheDocument();
});

it("reads the queue as soon as the operator returns to the tab, and not before", async () => {
  await open();
  await setVisibility("hidden");
  server.read = () => ok(queueAt(2));
  await wait(120_000);
  expect(reads).toHaveLength(1);

  await setVisibility("visible");
  expect(screen.getByText("revision 2")).toBeInTheDocument();
});

it("recovers by itself from a read that never answers", async () => {
  await open();
  server.read = () => NEVER;
  await wait(26_000);
  expect(screen.getByText("AIST could not read the queue.")).toBeInTheDocument();
  expect(screen.getByText("revision 1")).toBeInTheDocument();

  server.read = () => ok(queueAt(2));
  await wait(26_000);
  expect(screen.getByText("revision 2")).toBeInTheDocument();
  expect(screen.queryByText("AIST could not read the queue.")).not.toBeInTheDocument();
});

it("shows the queue on Refresh while the first read never answers", async () => {
  server.read = () => NEVER;
  await open();
  server.read = () => ok(queueAt(1));
  await clickRefresh();
  expect(screen.getByText("revision 1")).toBeInTheDocument();
});

it("keeps updating after Refresh reaches its limit, and says why it was turned down", async () => {
  server.refresh = () => refused(429, { detail: "Expected available in 90 seconds." });
  await open();
  await clickRefresh();
  expect(screen.getByText(/Expected available in 90 seconds/)).toBeInTheDocument();

  server.read = () => ok(queueAt(2));
  await wait(10_000);
  expect(screen.getByText("revision 2")).toBeInTheDocument();
  expect(screen.getByText(/Expected available in 90 seconds/)).toBeInTheDocument();
});

it("says a Refresh was not accepted when no worker could be asked", async () => {
  server.refresh = () => refused(500);
  await open();
  await clickRefresh();
  expect(screen.getByText("Refresh was not accepted.")).toBeInTheDocument();
  expect(refreshButton()).toHaveAttribute("aria-busy", "false");
});

it("holds Refresh as under way until a newer snapshot lands", async () => {
  server.read = () => ok(queueAt(1, { fetched_at: EARLIER }));
  await open();
  await clickRefresh();
  await wait(5_000);
  expect(refreshButton()).toHaveAttribute("aria-busy", "true");

  server.read = () => ok(queueAt(1, { fetched_at: LATER }));
  await wait(3_000);
  expect(refreshButton()).toHaveAttribute("aria-busy", "false");
  expect(screen.getByText("Re-read: no item changed status.")).toBeInTheDocument();
});

it("says so when a Refresh brings no newer snapshot", async () => {
  server.read = () => ok(queueAt(1, { fetched_at: EARLIER }));
  await open();
  await clickRefresh();
  await wait(31_000);
  expect(refreshButton()).toHaveAttribute("aria-busy", "false");
  expect(screen.getByText(/The gateway has not been re-read yet/)).toBeInTheDocument();
});

it("tells a queue waiting for its due read from one nobody is reading", async () => {
  server.read = () => ok(queueAt(1, { fetched_at: EARLIER, stale: true }));
  await open();
  expect(screen.getByText(/a fresh read is on its way/)).toBeInTheDocument();

  server.read = () => ok(queueAt(1, { fetched_at: EARLIER, stale: true, overdue: true }));
  await wait(10_000);
  expect(screen.getByText(/the gateway has not been re-read since/)).toBeInTheDocument();
});

it("names the order the rows are in while another one cannot be read", async () => {
  await open();
  server.read = () => refused(502);
  await sortByTokens();
  expect(reads.at(-1)).toContain("ordering=tokens");
  expect(screen.getByText("revision 1")).toBeInTheDocument();
  expect(screen.getByText("AIST could not read the queue.")).toBeInTheDocument();
  expect(tokensHeader()).not.toHaveAttribute("aria-sort");

  server.read = () => ok(queueAt(1));
  await wait(10_000);
  expect(tokensHeader()).toHaveAttribute("aria-sort", "ascending");
});

it("never goes back to an older queue when the operator returns to an earlier order", async () => {
  await open();
  server.read = () => ok(queueAt(5));
  await sortByTokens();
  await sortByTokens();
  expect(tokensHeader()).toHaveAttribute("aria-sort", "descending");

  server.read = () => NEVER;
  await sortByTokens();
  expect(reads.at(-1)).not.toContain("ordering=");
  expect(screen.getByText("revision 5")).toBeInTheDocument();
});

it("keeps the queue and a half-typed command through an answer without the queue", async () => {
  await open();
  await openCommand("job-login");
  typeReason("Half typed");

  server.read = () => ok(unavailable(new Date().toISOString()));
  await wait(10_000);
  expect(screen.getByText(/The gateway turned the token down/)).toBeInTheDocument();
  expect(screen.getByText("revision 1")).toBeInTheDocument();
  expect(screen.getByLabelText("Reason")).toHaveValue("Half typed");
});

it("follows a Refresh of an unavailable queue until the queue appears", async () => {
  server.read = () => ok(unavailable(EARLIER));
  await open();
  await clickRefresh();
  expect(refreshButton()).toHaveAttribute("aria-busy", "true");

  server.read = () => ok(queueAt(1, { fetched_at: LATER }));
  await wait(3_000);
  expect(screen.getByText("revision 1")).toBeInTheDocument();
  expect(refreshButton()).toHaveAttribute("aria-busy", "false");
});

it("does not read a finished run again, and says so on Refresh", async () => {
  server.read = () => ok(queueAt(1, { finished: true }));
  server.refresh = () => refused(202, { requested_at: null });
  await open();
  await wait(120_000);
  expect(reads).toHaveLength(1);

  await clickRefresh();
  expect(screen.getByText("There is nothing newer to read for this run.")).toBeInTheDocument();
});

it("follows a finished run again after a command changes it", async () => {
  server.read = () => ok(queueAt(1, { finished: true, fetched_at: EARLIER }));
  server.outcome = () => ok(applied(1));
  await open();
  await sendCommand("job-login");
  expect(screen.getByText(/revision 1→2/)).toBeInTheDocument();

  server.read = () => ok(queueAt(2, { finished: true, fetched_at: LATER }));
  await wait(3_000);
  expect(screen.getByText("revision 2")).toBeInTheDocument();
});

it("does not take a queue read before a command was answered for the one it changed", async () => {
  server.read = () => ok(queueAt(1, { finished: true, fetched_at: "2026-01-01T00:00:00Z" }));
  await open();
  await sendCommand("job-login");
  server.read = () => ok(queueAt(2, { finished: true, fetched_at: "2026-01-01T00:00:10Z" }));
  await setVisibility("hidden");
  await setVisibility("visible");
  expect(screen.getByText("revision 2")).toBeInTheDocument();

  server.outcome = () => ok(applied(2));
  await wait(9_000);
  expect(screen.getByText("revision 2")).toBeInTheDocument();
  server.read = () => ok(queueAt(3, { finished: true, fetched_at: LATER }));
  await wait(3_000);
  expect(screen.getByText("revision 3")).toBeInTheDocument();
});

it("keeps reading a finished run while a command it answered is not shown yet", async () => {
  server.read = () => ok(queueAt(1, { finished: true, stale: true, fetched_at: EARLIER }));
  await open();
  await wait(60_000);
  server.read = () => ok(queueAt(2, { finished: true, fetched_at: LATER }));
  await wait(10_000);
  expect(screen.getByText("revision 2")).toBeInTheDocument();
});

it("keeps the news of what a command changed when its receipt comes after the queue", async () => {
  server.read = () => ok(queueAt(1, { fetched_at: EARLIER }));
  await open();
  await sendCommand("job-login");
  server.read = () => ok(queueAt(2, { fetched_at: LATER }));
  await setVisibility("hidden");
  await setVisibility("visible");
  server.outcome = () => ok(applied(1));
  await wait(2_500);
  expect(screen.getByText(/Receipt: applied/)).toBeInTheDocument();
  expect(screen.getByText("Updated: revision 2.")).toBeInTheDocument();
  expect(screen.queryByText("Re-read: no item changed status.")).not.toBeInTheDocument();
});

it("keeps a command's answer that came while the operator was away, after the server forgets it", async () => {
  await open();
  await sendCommand("job-login");
  await setVisibility("hidden");
  server.outcome = () => ok(refusedAs("STALE", "The run moved on."));
  await wait(10_000);
  server.outcome = () => ok({ state: "unknown", done: false, answered_at: null });
  await wait(11 * 60_000);
  await setVisibility("visible");
  await wait(3_000);
  expect(screen.getByText(/Refused: STALE/)).toBeInTheDocument();
});

it("reports what became of each command when several are sent in a row", async () => {
  await open();
  await sendCommand("job-login");
  await sendCommand("job-upload");
  let answered = 0;
  server.outcome = () => {
    answered += 1;
    return ok(answered === 1 ? refusedAs("STALE", "The run moved on.") : applied(1));
  };
  await wait(5_000);
  const outcomes = document.getElementById("dq-command-status");
  expect(outcomes).toHaveTextContent("cancel · job-login Refused: STALE — The run moved on.");
  expect(outcomes).toHaveTextContent("cancel · job-upload Receipt: applied · revision 1→2.");
});

it("says a command's result could not be read instead of blaming the gateway", async () => {
  server.outcome = () => refused(429, { detail: "Too many requests." });
  await open();
  await sendCommand("job-login");
  await wait(5_000);
  expect(screen.getByText(/its result could not be read. Too many requests/)).toBeInTheDocument();
});
