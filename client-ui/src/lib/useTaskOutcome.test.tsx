// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { fetchJson } from "./api";
import { useTaskOutcome } from "./useTaskOutcome";

vi.mock("./api", async () => ({
  ...(await vi.importActual<typeof import("./api")>("./api")),
  fetchJson: vi.fn(),
}));

const STATUS_URL = "/api/work-item-providers/7/validate/task-1/";
const PENDING = { state: "PENDING", done: false, valid: null, detail: "" };

function Follow({ onDone, onTimeout }: { onDone: (status: unknown) => void; onTimeout: () => void }) {
  useTaskOutcome(STATUS_URL, { onDone, onTimeout });
  return null;
}

/** Renders a follower of the task at STATUS_URL and lets ``seconds`` of polling pass. */
async function follow(seconds: number) {
  const onDone = vi.fn();
  const onTimeout = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Follow onDone={onDone} onTimeout={onTimeout} />
    </QueryClientProvider>,
  );
  for (let elapsed = 0; elapsed <= seconds; elapsed += 2) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
  }
  return { onDone, onTimeout };
}

describe("useTaskOutcome", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.mocked(fetchJson).mockReset();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("reports the final status of a task once it is done", async () => {
    const done = { state: "SUCCESS", done: true, valid: true, detail: "" };
    vi.mocked(fetchJson).mockResolvedValueOnce(PENDING).mockResolvedValueOnce(PENDING).mockResolvedValue(done);

    const { onDone, onTimeout } = await follow(20);

    expect(onDone).toHaveBeenCalledTimes(1);
    expect(onDone).toHaveBeenCalledWith(done);
    expect(onTimeout).not.toHaveBeenCalled();
    expect(fetchJson).toHaveBeenCalledTimes(3);
  });

  it("gives up on a task that never finishes after five minutes of polling", async () => {
    vi.mocked(fetchJson).mockResolvedValue(PENDING);

    const { onDone, onTimeout } = await follow(360);

    expect(onTimeout).toHaveBeenCalledTimes(1);
    expect(onDone).not.toHaveBeenCalled();
    expect(fetchJson).toHaveBeenCalledTimes(150);
  });

  it("reports a task's result after a poll that never answered", async () => {
    vi.spyOn(AbortSignal, "timeout").mockImplementation((ms) => {
      const controller = new AbortController();
      setTimeout(() => controller.abort(), ms);
      return controller.signal;
    });
    const done = { state: "SUCCESS", done: true, valid: true, detail: "" };
    vi.mocked(fetchJson)
      .mockImplementationOnce(
        (_url, init) =>
          new Promise((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () => reject(new Error("aborted")));
          }),
      )
      .mockResolvedValue(done);

    const { onDone } = await follow(30);

    expect(onDone).toHaveBeenCalledWith(done);
  });

  it("gives up when the status endpoint keeps failing", async () => {
    vi.mocked(fetchJson).mockRejectedValue(new Error("Not found"));

    const { onDone, onTimeout } = await follow(360);

    expect(onTimeout).toHaveBeenCalledTimes(1);
    expect(onDone).not.toHaveBeenCalled();
    expect(fetchJson).toHaveBeenCalledTimes(150);
  });
});
