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

type Body = { findings: Record<string, unknown>[]; tier: string; stand: string };
let refusal = "";
let started: Body[] = [];
let source = false;

beforeEach(() => {
  installMatchMediaStub();
  installPopoverTestEnv();
  refusal = "";
  started = [];
  source = false;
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
        findings: asked.findings.map(({ finding }) => ({
          finding, title: `Finding ${finding}`, severity: "High", addresses: [source ? "app.py:10" : STAGE],
        })),
        outcome_url: source ? null : `/outcome/${JSON.parse(String(init?.body)).request_id}`,
      };
    }
    return {
      state: "done", done: true, accepted: true,
      receipt: {
        tier: asked.tier || "stage", stand: asked.stand || "stage",
        // DAST never admits a request one of whose rows it refuses.
        refusal: refusal && asked.findings.some(({ finding }) => finding === 7) ? "Nothing can be re-tested as asked." : "",
        environments: [
          { tier: "stage", stand: "stage", label: "stage", production: false },
          { tier: "prod", stand: "prod", label: "prod", production: true },
        ],
        findings: asked.findings.map(({ finding }) => ({
          refusal: finding === 7 ? refusal : "",
          places: [{ tier: "stage", stand: "stage", address: STAGE }, { tier: "prod", stand: "prod", address: PROD }],
        })),
      },
    };
  });
});
afterEach(() => { cleanup(); vi.clearAllMocks(); });

function open(...findings: number[]) {
  const onStarted = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RetestDialog appearance="admin" findings={findings} previewUrl="/preview/" startUrl="/start/"
        onClose={() => undefined} onStarted={onStarted} />
    </QueryClientProvider>,
  );
  return onStarted;
}
const start = () => fireEvent.click(screen.getByRole("button", { name: /Start re-test/ }));
const add = (field: HTMLElement, address: string) => {
  fireEvent.change(field, { target: { value: address } });
  fireEvent.keyDown(field, { key: "Enter", keyCode: 13 });
};

it("re-tests a finding as it is when the requester says nothing about it", async () => {
  const onStarted = open(7);

  expect(await screen.findByText(STAGE)).toBeTruthy();
  start();
  await waitFor(() => expect(onStarted).toHaveBeenCalled());
  expect(started).toEqual([{ findings: [{ finding: 7, note: "" }], tier: "", stand: "" }]);
});

it("passes on the address, the note and the environment the requester chose", async () => {
  const onStarted = open(7);
  add(await screen.findByRole("combobox", { name: "Where to check Finding 7" }), PROD);
  fireEvent.change(screen.getByRole("textbox", { name: "Note" }), { target: { value: "Fixed in 2.1" } });
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "Prepare environment" }));
  fireEvent.click(await screen.findByTitle("prod"));
  start();

  await waitFor(() => expect(onStarted).toHaveBeenCalled());
  expect(started).toEqual([
    { findings: [{ finding: 7, note: "Fixed in 2.1", addresses: [PROD] }], tier: "prod", stand: "prod" },
  ]);
});

it("adds what is said of one finding to what is said of all", async () => {
  const onStarted = open(7, 8);
  fireEvent.click(await screen.findByRole("button", { name: "Add details for Finding 8" }));
  add(screen.getByRole("combobox", { name: "Where to check Finding 8" }), PROD);
  fireEvent.change(screen.getByRole("textbox", { name: "Note for Finding 8" }), { target: { value: "Only there" } });
  fireEvent.change(screen.getByRole("textbox", { name: "Note for all findings" }), { target: { value: "Fixed in 2.1" } });
  start();

  await waitFor(() => expect(onStarted).toHaveBeenCalled());
  expect(started[0].findings).toEqual([
    { finding: 7, note: "Fixed in 2.1" }, { finding: 8, note: "Fixed in 2.1\nOnly there", addresses: [PROD] },
  ]);
});

it("shows what DAST cannot re-test and re-tests the others without it", async () => {
  refusal = "this finding is not on record";
  const onStarted = open(7, 8);

  expect(await screen.findByText(refusal)).toBeTruthy();
  expect((screen.getByRole("button", { name: /Start re-test/ }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Leave out" }));
  start();
  await waitFor(() => expect(onStarted).toHaveBeenCalled());
  expect(started[0].findings).toEqual([{ finding: 8, note: "" }]);
});

it("re-tests a finding in the source where it is, without an environment", async () => {
  source = true;
  const onStarted = open(7);

  expect(await screen.findByText("app.py:10")).toBeTruthy();
  expect(screen.getByText("release/1")).toBeTruthy();
  expect(screen.queryByRole("combobox")).toBeNull();
  start();
  await waitFor(() => expect(onStarted).toHaveBeenCalled());
  expect(started[0].findings).toEqual([{ finding: 7, note: "" }]);
});
