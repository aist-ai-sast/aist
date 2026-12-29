// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { fetchJson } from "../../lib/api";
import { installMatchMediaStub, installPopoverTestEnv } from "../../lib/testPopoverEnv";
import RetestDialog from "./RetestDialog";

vi.mock("../../lib/api", async (original) => ({ ...(await original<object>()), fetchJson: vi.fn() }));

const STAGE = "https://stage.example.test";
const PROD = "https://shop.example.com";
const FINDINGS = [7];

type Body = { findings: Record<string, unknown>[]; tier: string; stand: string };
let refusal = "";
let started: Body[] = [];
let source = false;
let found = STAGE;

beforeEach(() => {
  installMatchMediaStub();
  installPopoverTestEnv();
  refusal = "";
  started = [];
  source = false;
  found = STAGE;
  let asked: Body;
  vi.mocked(fetchJson).mockImplementation(async (url, init) => {
    if (url === "/start/") {
      started.push(JSON.parse(String(init?.body)));
      return {};
    }
    if (url === "/preview/") {
      asked = JSON.parse(String(init?.body));
      return {
        project: "Shop",
        version: source ? "release/1" : "",
        queue_notice: "",
        findings: [{ finding: 7, title: "Open redirect", severity: "High", found_at: source ? "" : found, address: source ? "app.py:10" : found }],
        outcome_url: source ? null : `/outcome/${JSON.parse(String(init?.body)).request_id}`,
      };
    }
    return {
      state: "done", done: true, accepted: true,
      receipt: {
        tier: asked.tier || "stage", stand: asked.stand || "stage",
        // DAST never admits a request one of whose rows it refuses.
        refusal: refusal && "Nothing can be re-tested as asked.",
        environments: [
          { tier: "stage", stand: "stage", label: "stage", production: false },
          { tier: "prod", stand: "prod", label: "prod", production: true },
        ],
        findings: [{
          address: asked.findings[0].address ?? found, refusal,
          places: [{ tier: "stage", stand: "stage", address: STAGE }, { tier: "prod", stand: "prod", address: PROD }],
        }],
      },
    };
  });
});
afterEach(() => { cleanup(); vi.clearAllMocks(); });

function open() {
  const onStarted = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RetestDialog appearance="admin" findings={FINDINGS} previewUrl="/preview/" startUrl="/start/"
        onClose={() => undefined} onStarted={onStarted} />
    </QueryClientProvider>,
  );
  return onStarted;
}
const address = () => screen.getByRole("combobox", { name: `Address for ${STAGE}` }) as HTMLInputElement;
const start = () => fireEvent.click(screen.getByRole("button", { name: /Start re-test/ }));

it("re-tests a finding on the environment it was moved to", async () => {
  const onStarted = open();
  await waitFor(() => expect(address().value).toBe(STAGE));

  fireEvent.mouseDown(screen.getByRole("combobox", { name: "Check on" }));
  fireEvent.click(await screen.findByTitle("prod"));

  await waitFor(() => expect(address().value).toBe(PROD));
  expect(screen.getByText("These checks run on production.")).toBeTruthy();
  start();
  await waitFor(() => expect(onStarted).toHaveBeenCalled());
  expect(started).toEqual([
    { findings: [{ finding: 7, note: "", found_at: STAGE, address: PROD }], tier: "prod", stand: "prod" },
  ]);
});

it("shows why DAST refuses an address and starts nothing until it is changed", async () => {
  const onStarted = open();
  await waitFor(() => expect(address().value).toBe(STAGE));
  refusal = "this address is excluded from testing";
  fireEvent.change(address(), { target: { value: "https://other.example.test" } });
  start();

  expect(await screen.findByText(refusal)).toBeTruthy();
  expect(started).toEqual([]);
  expect((screen.getByRole("button", { name: /Start re-test/ }) as HTMLButtonElement).disabled).toBe(true);

  refusal = "";
  fireEvent.change(address(), { target: { value: STAGE } });
  start();
  await waitFor(() => expect(onStarted).toHaveBeenCalled());
});

it("checks a finding where it was found when the target declares only a parent of that address", async () => {
  found = "https://api.stage.example.test";
  const onStarted = open();
  const field = await screen.findByRole("combobox", { name: `Address for ${found}` });

  expect((field as HTMLInputElement).value).toBe(found);
  start();
  await waitFor(() => expect(onStarted).toHaveBeenCalled());
  expect(started[0].findings).toEqual([{ finding: 7, note: "", found_at: found, address: found }]);
});

it("re-tests a finding in the source where it is, without an environment", async () => {
  source = true;
  const onStarted = open();

  expect(await screen.findByText("app.py:10")).toBeTruthy();
  expect(screen.getByText("release/1")).toBeTruthy();
  expect(screen.queryByRole("combobox")).toBeNull();
  start();
  await waitFor(() => expect(onStarted).toHaveBeenCalled());
  expect(started[0].findings).toEqual([{ finding: 7, note: "" }]);
});
